"""Offline mass-to-geometry planning, independent of instrument runtimes."""

from dataclasses import asdict, dataclass
from importlib.resources import files
import math
from fractions import Fraction

from .crucibles import CRUCIBLES, default_fill_percent

DEFAULT_YIELD = "0.55"
STAGE_NAMES = ("Affinage / neck", "Tête / shoulder", "Corps / body", "Pied / tail")


def finite_number(value, label):
    try:
        if isinstance(value, bool):
            raise ValueError()
        parts = str(value).strip().split("/")
        if len(parts) > 2:
            raise ValueError()
        result = float(Fraction(parts[0]) / Fraction(parts[1])) if len(parts)==2 else float(Fraction(parts[0]))
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        raise ValueError(f"Enter a finite number for {label}.") from error
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite.")
    return result


@dataclass(frozen=True)
class ProfileStage:
    name: str
    length_mm: float
    start_diameter_mm: float
    end_diameter_mm: float
    duration_h: float

    @property
    def volume_ml(self):
        a, b = self.start_diameter_mm, self.end_diameter_mm
        return math.pi*self.length_mm*(a*a+a*b+b*b)/12000


@dataclass(frozen=True)
class GrowthProfile:
    id: str
    name: str
    formula: str
    density_g_cm3: float
    reference_crucible_diameter_mm: float
    neck_diameter_mm: float
    neck_length_mm: float
    body_diameter_mm: float
    body_length_mm: float
    shoulder_half_angle_deg: float
    tail_half_angle_deg: float
    tail_end_diameter_mm: float
    pulling_speed_mm_h: float
    rotation_rpm: float
    recorded_crucibles_mm: tuple
    source_note: str

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("schema") != 1:
            raise ValueError("Unsupported growth-profile file.")
        try:
            values = {}
            text_keys = {"id", "name", "formula", "source_note"}
            for key in cls.__dataclass_fields__:
                if key in text_keys:
                    if not isinstance(data[key], str) or not data[key].strip():
                        raise ValueError(f"Invalid {key} in growth profile.")
                    values[key] = data[key]
                elif key == "recorded_crucibles_mm":
                    values[key] = tuple(finite_number(v, key) for v in data[key])
                else:
                    values[key] = finite_number(data[key], key)
            profile = cls(**values)
        except (KeyError, TypeError) as error:
            raise ValueError("Incomplete growth-profile file.") from error
        profile.validate()
        return profile

    def validate(self):
        for key in self.__dataclass_fields__:
            value=getattr(self,key)
            if isinstance(value,(int,float)) and (isinstance(value,bool) or not math.isfinite(value)):
                raise ValueError(f"Invalid {key} in growth profile.")
        for key in ("density_g_cm3", "reference_crucible_diameter_mm", "neck_diameter_mm",
                    "neck_length_mm", "body_diameter_mm", "body_length_mm", "pulling_speed_mm_h", "rotation_rpm"):
            if getattr(self, key) <= 0:
                raise ValueError(f"{key} must be positive.")
        if not self.neck_diameter_mm < self.body_diameter_mm < self.reference_crucible_diameter_mm:
            raise ValueError("Profile must satisfy neck diameter < body diameter < crucible diameter.")
        if not 0 <= self.tail_end_diameter_mm < self.body_diameter_mm:
            raise ValueError("Tail end diameter must be below the body diameter.")
        if not all(0 < angle < 90 for angle in (self.shoulder_half_angle_deg, self.tail_half_angle_deg)):
            raise ValueError("Taper half-angles must lie between 0 and 90 degrees.")

    def stages(self, scale=1.):
        n, b, t = (diameter*scale for diameter in
                   (self.neck_diameter_mm, self.body_diameter_mm, self.tail_end_diameter_mm))
        lengths = (self.neck_length_mm*scale,
                   (b-n)/2/math.tan(math.radians(self.shoulder_half_angle_deg)),
                   self.body_length_mm*scale,
                   (b-t)/2/math.tan(math.radians(self.tail_half_angle_deg)))
        diameters = ((n,n), (n,b), (b,b), (b,t))
        return tuple(ProfileStage(name, L, a, z, L/self.pulling_speed_mm_h)
                     for name, L, (a,z) in zip(STAGE_NAMES, lengths, diameters))

    @property
    def volume_ml(self):
        return sum(stage.volume_ml for stage in self.stages())

    def to_dict(self):
        return {"schema": 1, **asdict(self)}


def load_growth_profiles():
    import json
    root = files("cz_control").joinpath("recipes", "growth")
    profiles = tuple(GrowthProfile.from_dict(json.loads(path.read_text(encoding="utf-8")))
                     for path in sorted(root.iterdir(), key=lambda item: item.name) if path.name.endswith(".json"))
    if not profiles or len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("Growth recipe catalog is empty or contains duplicate identifiers.")
    return profiles


@dataclass(frozen=True)
class GrowthPlan:
    profile: GrowthProfile
    crucible: str
    fill_percent: float
    yield_fraction: float
    mass_factor: float
    density_g_cm3: float
    linear_scale: float
    charge_mass_g: float
    target_mass_g: float
    stages: tuple[ProfileStage, ...]

    @property
    def volume_ml(self):
        return sum(stage.volume_ml for stage in self.stages)

    @property
    def duration_h(self):
        return sum(stage.duration_h for stage in self.stages)

    @property
    def effective_fill_percent(self):
        return self.fill_percent*self.mass_factor

    @property
    def extrapolated(self):
        diameter = float(self.crucible.split()[0])
        return diameter not in self.profile.recorded_crucibles_mm

    def to_dict(self):
        return {"schema": 1, "kind": "cz-growth-plan", "profile": self.profile.to_dict(),
                "inputs": dict(crucible=self.crucible, fill_percent=self.fill_percent,
                               yield_fraction=self.yield_fraction, mass_factor=self.mass_factor,
                               density_g_cm3=self.density_g_cm3),
                "result": dict(linear_scale=self.linear_scale, charge_mass_g=self.charge_mass_g,
                               target_mass_g=self.target_mass_g, volume_ml=self.volume_ml,
                               duration_h=self.duration_h, stages=[asdict(stage) for stage in self.stages])}


def build_growth_plan(profile, crucible="50 mm", *, fill_percent=None,
                      yield_fraction=DEFAULT_YIELD, mass_factor=1, density_g_cm3=None):
    profile.validate()
    default = default_fill_percent(crucible)
    fill = finite_number(default if fill_percent is None else fill_percent, "charge fill (%)")
    eta = finite_number(yield_fraction, "charge-to-crystal yield")
    factor = finite_number(mass_factor, "weight factor")
    density = finite_number(profile.density_g_cm3 if density_g_cm3 is None else density_g_cm3, "crystal density")
    if not 0 < fill <= 100 or not 0 < eta <= 1 or factor <= 0 or density <= 0:
        raise ValueError("Fill must be in (0, 100], yield in (0, 1], and weight factor/density positive.")
    if fill*factor > 100 + 1e-9:
        raise ValueError("Weight factor would put the charge above 100% of crucible capacity.")
    capacity = float(CRUCIBLES[crucible])
    charge = capacity*fill/100*factor*density
    target = charge*eta
    volume = target/density
    if not all(math.isfinite(v) and v>0 for v in (charge,target,volume)):
        raise ValueError("Planned mass or volume is outside the supported numeric range.")
    scale = (volume/profile.volume_ml)**(1/3)
    stages = profile.stages(scale)
    if not all(math.isfinite(stage.volume_ml) and math.isfinite(stage.duration_h) for stage in stages):
        raise ValueError("Planned dimensions are too large.")
    if stages[2].start_diameter_mm >= float(crucible.split()[0]):
        raise ValueError("Planned body diameter reaches the crucible diameter.")
    return GrowthPlan(profile, crucible, fill, eta, factor, density, scale, charge, target, stages)


def plan_from_document(data):
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("kind") != "cz-growth-plan":
        raise ValueError("Unsupported growth-plan file.")
    try:
        profile = GrowthProfile.from_dict(data["profile"])
        inputs = data["inputs"]
        if not isinstance(inputs, dict):
            raise ValueError("Invalid growth-plan inputs.")
        # Recompute geometry; never trust a saved result or timing table.
        return build_growth_plan(profile, **inputs)
    except (KeyError, TypeError) as error:
        raise ValueError("Incomplete growth-plan file.") from error


@dataclass(frozen=True)
class WeightMarker:
    crucible: str
    mass_g: float
    fill_percent: float


def default_weight_markers(profile, *, yield_fraction=DEFAULT_YIELD, density_g_cm3=None):
    """Mark default-charge predictions, separately from geometric reference sizes."""
    markers=[]
    for crucible in CRUCIBLES:
        plan=build_growth_plan(profile,crucible,yield_fraction=yield_fraction,density_g_cm3=density_g_cm3)
        markers.append(WeightMarker(crucible,plan.target_mass_g,plan.fill_percent))
    return tuple(sorted(markers,key=lambda marker:marker.mass_g))


def build_growth_plan_for_mass(profile, crucible, target_mass_g, *, fill_percent=None,
                               yield_fraction=DEFAULT_YIELD, density_g_cm3=None):
    """Select final weight directly; derive charge and the legacy mass multiplier."""
    default=default_fill_percent(crucible)
    fill=finite_number(default if fill_percent is None else fill_percent,"charge fill (%)")
    eta=finite_number(yield_fraction,"charge-to-crystal yield")
    density=finite_number(profile.density_g_cm3 if density_g_cm3 is None else density_g_cm3,"density")
    target=finite_number(target_mass_g,"target crystal mass")
    if not 0<fill<=100 or not 0<eta<=1 or density<=0 or target<=0:
        raise ValueError("Target weight/density must be positive; fill in (0,100], yield in (0,1].")
    capacity=float(CRUCIBLES[crucible])
    required_fill=target/eta/density/capacity*100
    if required_fill>100+1e-9:
        raise ValueError(f"{target:.2f} g requires {required_fill:.1f}% charge fill in the {crucible} crucible. "
                         "Choose a larger crucible or lower target weight.")
    factor=target/(capacity*fill/100*density*eta)
    return build_growth_plan(profile,crucible,fill_percent=fill,yield_fraction=eta,
                             density_g_cm3=density,mass_factor=factor)
