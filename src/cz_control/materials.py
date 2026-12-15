"""Formula-based feed stoichiometry; no instrument or growth-process control.

Extends the supplied Crystal Ingredient calculator to arbitrary explicit recipes.
Atomic and isotope masses come from periodictable. Reactions are atom-balanced,
but this does not establish chemical feasibility or charge compensation.
"""

from dataclasses import asdict, dataclass, field
from fractions import Fraction
import math

import periodictable as pt


def positive(value: float, label: str, *, upper: float | None = None) -> float:
    if not math.isfinite(value) or value <= 0 or (upper is not None and value > upper):
        raise ValueError(f"{label} must be finite and > 0" + (f" and ≤ {upper}." if upper else "."))
    return value


def parsed_formula(formula: str):
    try:
        value = pt.formula(formula.strip())
        if (not value.atoms or value.charge != 0 or not math.isfinite(value.mass) or value.mass <= 0
                or any(not math.isfinite(count) or count <= 0 for count in value.atoms.values())):
            raise ValueError("empty, charged or invalid composition")
        return value
    except Exception as error:
        raise ValueError(f"Invalid neutral chemical formula '{formula}': {error}") from error


def molar_mass(formula: str) -> float:
    return float(parsed_formula(formula).mass)


def atom_counts(formula: str, *, isotopes: bool = False) -> dict[str, Fraction]:
    counts: dict[str, Fraction] = {}
    for atom, count in parsed_formula(formula).atoms.items():
        symbol = getattr(atom, "element", atom).symbol
        if isotopes and getattr(atom, "isotope", 0):
            symbol += f"[{atom.isotope}]"
        counts[symbol] = counts.get(symbol, Fraction(0)) + Fraction(str(count))
    return counts


def get_element(symbol: str):
    try:
        element = pt.elements.symbol(symbol.strip())
        if element.number <= 0:
            raise ValueError("not an element")
        return element
    except Exception as error:
        raise ValueError(f"Unknown element symbol '{symbol}'.") from error


def dopant_atomic_mass(symbol: str, isotope: int | None = None) -> float:
    element = get_element(symbol)
    try:
        if isotope is not None and (type(isotope) is not int or isotope <= 0):
            raise ValueError("mass number must be a positive integer")
        mass = element.mass if isotope is None else element[isotope].mass
        return positive(float(mass), "Atomic mass")
    except Exception as error:
        raise ValueError(f"Isotope {isotope}{symbol} is not available.") from error


def trivalent_oxide_molar_mass(symbol: str, isotope: int | None = None) -> float:
    return 2 * dopant_atomic_mass(symbol, isotope) + 3 * pt.O.mass


@dataclass
class CrystalRecipe:
    aliases: tuple[str, ...]
    crystal_formula: str
    density_g_cm3: float | None
    precursors: list[tuple[str, float]]
    note: str = ""
    substitution_precursor: str | None = None
    substitution_sites_per_formula_unit: float = 1
    byproducts: list[tuple[str, float]] = field(default_factory=list)
    substitution_element: str | None = None
    precursor_purities: list[float] = field(default_factory=list)


def _template(formula, name, precursors, *, byproducts=(), density=None, site=None, source=None):
    return CrystalRecipe((formula.lower(), name), formula, density, list(precursors),
                         "Stoichiometric starting template; review the actual preparation route.",
                         source, float(atom_counts(formula).get(site, 1)) if site else 1,
                         list(byproducts), site)


# Densities are deliberately absent unless supplied with the original calculator.
# All templates are checked by the same elemental-balance validator as custom recipes.
CRYSTAL_DB = {
    "cawo4": _template("CaWO4", "calcium tungstate", [("CaCO3", 1), ("WO3", 1)],
                       byproducts=[("CO2", 1)], density=6.06, site="Ca", source="CaCO3"),
    "camoo4": _template("CaMoO4", "calcium molybdate", [("CaCO3", 1), ("MoO3", 1)], byproducts=[("CO2", 1)], site="Ca", source="CaCO3"),
    "znwo4": _template("ZnWO4", "zinc tungstate", [("ZnO", 1), ("WO3", 1)], site="Zn", source="ZnO"),
    "cdwo4": _template("CdWO4", "cadmium tungstate", [("CdO", 1), ("WO3", 1)], site="Cd", source="CdO"),
    "pbwo4": _template("PbWO4", "lead tungstate", [("PbO", 1), ("WO3", 1)], site="Pb", source="PbO"),
    "srwo4": _template("SrWO4", "strontium tungstate", [("SrCO3", 1), ("WO3", 1)], byproducts=[("CO2", 1)], site="Sr", source="SrCO3"),
    "bawo4": _template("BaWO4", "barium tungstate", [("BaCO3", 1), ("WO3", 1)], byproducts=[("CO2", 1)], site="Ba", source="BaCO3"),
    "yag": _template("Y3Al5O12", "YAG", [("Y2O3", 1.5), ("Al2O3", 2.5)], site="Y", source="Y2O3"),
    "luag": _template("Lu3Al5O12", "LuAG", [("Lu2O3", 1.5), ("Al2O3", 2.5)], site="Lu", source="Lu2O3"),
    "yap": _template("YAlO3", "YAP", [("Y2O3", .5), ("Al2O3", .5)], site="Y", source="Y2O3"),
    "yso": _template("Y2SiO5", "YSO", [("Y2O3", 1), ("SiO2", 1)], site="Y", source="Y2O3"),
    "lso": _template("Lu2SiO5", "LSO", [("Lu2O3", 1), ("SiO2", 1)], site="Lu", source="Lu2O3"),
    "bgo": _template("Bi4Ge3O12", "BGO", [("Bi2O3", 2), ("GeO2", 3)], site="Bi", source="Bi2O3"),
    "linbo3": _template("LiNbO3", "lithium niobate", [("Li2CO3", .5), ("Nb2O5", .5)], byproducts=[("CO2", .5)], site="Li", source="Li2CO3"),
    "litao3": _template("LiTaO3", "lithium tantalate", [("Li2CO3", .5), ("Ta2O5", .5)], byproducts=[("CO2", .5)], site="Li", source="Li2CO3"),
    "srtio3": _template("SrTiO3", "strontium titanate", [("SrCO3", 1), ("TiO2", 1)], byproducts=[("CO2", 1)], site="Sr", source="SrCO3"),
    "batio3": _template("BaTiO3", "barium titanate", [("BaCO3", 1), ("TiO2", 1)], byproducts=[("CO2", 1)], site="Ba", source="BaCO3"),
    "spinel": _template("MgAl2O4", "magnesium aluminate spinel", [("MgO", 1), ("Al2O3", 1)], site="Mg", source="MgO"),
    "sapphire": _template("Al2O3", "sapphire", [("Al2O3", 1)], site="Al", source="Al2O3"),
    "quartz": _template("SiO2", "silica", [("SiO2", 1)]),
    "caf2": _template("CaF2", "calcium fluoride", [("CaF2", 1)], site="Ca", source="CaF2"),
    "lif": _template("LiF", "lithium fluoride", [("LiF", 1)], site="Li", source="LiF"),
    "nacl": _template("NaCl", "sodium chloride", [("NaCl", 1)]),
    "si": _template("Si", "silicon", [("Si", 1)]),
    "ge": _template("Ge", "germanium", [("Ge", 1)]),
}
CRYSTAL_DB["cawo4"].aliases += ("scheelite",)


def normalize_name(name: str) -> str:
    return " ".join(name.strip().lower().split())


def resolve_crystal(name: str) -> CrystalRecipe:
    for key, recipe in CRYSTAL_DB.items():
        if normalize_name(name) in {normalize_name(alias) for alias in (key, recipe.crystal_formula, *recipe.aliases)}:
            return recipe
    raise ValueError(f"Unknown crystal '{name}'. Choose Custom recipe to enter its formula and precursors.")


def reaction_residual(recipe: CrystalRecipe) -> dict[str, float]:
    balance = {key: -value for key, value in atom_counts(recipe.crystal_formula, isotopes=True).items()}
    for sign, chemicals in ((1, recipe.precursors), (-1, recipe.byproducts)):
        for formula, coefficient in chemicals:
            positive(coefficient, f"Coefficient for {formula}")
            for atom, count in atom_counts(formula, isotopes=True).items():
                balance[atom] = balance.get(atom, Fraction(0)) + sign * Fraction(str(coefficient)) * count
    return {atom: float(count) for atom, count in balance.items() if abs(count) > Fraction(1, 10**9)}


def validate_recipe(recipe: CrystalRecipe) -> None:
    if not recipe.precursors:
        raise ValueError("Enter at least one precursor.")
    if recipe.density_g_cm3 is not None:
        positive(recipe.density_g_cm3, "Density")
    if recipe.precursor_purities and len(recipe.precursor_purities) != len(recipe.precursors):
        raise ValueError("Supply one purity per precursor.")
    for value in recipe.precursor_purities:
        positive(value, "Precursor purity", upper=1)
    residual = reaction_residual(recipe)
    if residual:
        raise ValueError("Unbalanced host reaction (input minus output atoms): " +
                         ", ".join(f"{atom} {count:+g}" for atom, count in residual.items()) +
                         ". Correct the coefficients or include missing products/atmosphere reactants.")


def balance_formulas(target: str, precursors: list[str], byproducts: list[str]) -> tuple[list[float], list[float]]:
    """Solve exact atom balances with one target formula unit; reject ambiguity."""
    if not precursors:
        raise ValueError("Enter at least one precursor.")
    compounds = [atom_counts(formula, isotopes=True) for formula in precursors + byproducts]
    target_atoms = atom_counts(target, isotopes=True)
    atoms = sorted(set(target_atoms).union(*(set(compound) for compound in compounds)))
    count = len(compounds)
    rows = [[compound.get(atom, Fraction(0)) * (1 if i < len(precursors) else -1)
             for i, compound in enumerate(compounds)] + [target_atoms.get(atom, Fraction(0))] for atom in atoms]
    pivot_row, pivots = 0, []
    for column in range(count):
        pivot = next((i for i in range(pivot_row, len(rows)) if rows[i][column]), None)
        if pivot is None:
            continue
        rows[pivot_row], rows[pivot] = rows[pivot], rows[pivot_row]
        divisor = rows[pivot_row][column]
        rows[pivot_row] = [value / divisor for value in rows[pivot_row]]
        for i in range(len(rows)):
            if i != pivot_row and rows[i][column]:
                factor = rows[i][column]
                rows[i] = [a - factor * b for a, b in zip(rows[i], rows[pivot_row])]
        pivots.append(column)
        pivot_row += 1
    if any(all(value == 0 for value in row[:count]) and row[-1] != 0 for row in rows):
        raise ValueError("These chemicals cannot balance the target. Include missing reactants or byproducts.")
    if len(pivots) != count:
        raise ValueError("Recipe is ambiguous. Enter explicit coefficients to choose the preparation route.")
    values = [Fraction(0)] * count
    for row, column in enumerate(pivots):
        values[column] = rows[row][-1]
    if any(value <= 0 for value in values):
        raise ValueError("Balance needs zero or negative coefficients. Remove unused chemicals or move them to the other side.")
    return ([float(value) for value in values[:len(precursors)]],
            [float(value) for value in values[len(precursors):]])


@dataclass(frozen=True)
class DopantSpec:
    element: str
    ppm: float
    precursor_formula: str
    host_element: str
    host_precursor: str
    isotope: int | None = None
    purity: float = 1
    incorporation: float = 1


def calculate_recipe(recipe: CrystalRecipe, amount: float, *, basis: str = "mass",
                     process_factor: float = 1, dopant: DopantSpec | None = None) -> dict:
    validate_recipe(recipe)
    positive(amount, "Target amount")
    positive(process_factor, "Process factor")
    if basis not in {"mass", "volume"}:
        raise ValueError("Target basis must be mass or volume.")
    if basis == "volume" and recipe.density_g_cm3 is None:
        raise ValueError("Enter a measured/reference density for a volume target, or use a mass target.")
    mass = amount * process_factor * (recipe.density_g_cm3 if basis == "volume" else 1)
    positive(mass, "Equivalent host mass")
    host_molar_mass = molar_mass(recipe.crystal_formula)
    moles = mass / host_molar_mass
    positive(moles, "Host formula amount")
    coefficients = [coefficient for _, coefficient in recipe.precursors]
    dopant_result = None
    warnings = ["Atom balance verifies bookkeeping, not reaction feasibility or growth conditions."]
    if dopant:
        positive(dopant.ppm, "Dopant site ppm", upper=999999.999999)
        positive(dopant.purity, "Dopant precursor purity", upper=1)
        positive(dopant.incorporation, "Incorporation fraction", upper=1)
        element = get_element(dopant.element).symbol
        site = get_element(dopant.host_element).symbol
        if element == site:
            raise ValueError("Dopant must differ from the substituted host element.")
        host_sites = float(atom_counts(recipe.crystal_formula).get(site, 0))
        if not host_sites:
            raise ValueError(f"Host formula has no {site} substitution sites.")
        matches = [i for i, (formula, _) in enumerate(recipe.precursors) if formula == dopant.host_precursor]
        if len(matches) != 1:
            raise ValueError("Select one unique host precursor to reduce for substitution.")
        index = matches[0]
        source_atoms = atom_counts(dopant.host_precursor)
        source_sites = float(source_atoms.get(site, 0))
        if not source_sites:
            raise ValueError(f"Selected host precursor contains no {site}.")
        ancillary = {"O", "C", "H", "F", "Cl", "Br", "I"}
        co_elements = set(source_atoms) - {site} - ancillary
        if co_elements:
            raise ValueError("Host precursor also supplies other elements; use an explicit custom doped formula/reaction.")
        dopant_formula = parsed_formula(dopant.precursor_formula)
        dopant_atoms = atom_counts(dopant.precursor_formula)
        ions = float(dopant_atoms.get(element, 0))
        if not ions:
            raise ValueError("Dopant precursor does not contain the selected dopant element.")
        if set(dopant_atoms) - {element} - ancillary:
            raise ValueError("Dopant precursor also supplies other host elements; use an explicit custom doped formula/reaction.")
        feed_fraction = dopant.ppm / 1e6 / dopant.incorporation
        if feed_fraction >= 1:
            raise ValueError("Required feed-site fraction must be below 1.")
        target_ion_moles = moles * host_sites * dopant.ppm / 1e6
        ion_moles = moles * host_sites * feed_fraction
        coefficients[index] -= host_sites * feed_fraction / source_sites
        if coefficients[index] < 0:
            raise ValueError("Substitution needs more host precursor than the recipe contains.")
        precursor_mass = float(dopant_formula.mass)
        atomic_mass = dopant_atomic_mass(element, dopant.isotope)
        if dopant.isotope is not None:
            if any(getattr(atom, "isotope", 0) for atom in dopant_formula.atoms
                   if getattr(atom, "element", atom).symbol == element):
                raise ValueError("Specify the dopant isotope either in its formula or in the isotope field, not both.")
            precursor_mass += ions * (atomic_mass - get_element(element).mass)
        precursor_moles = ion_moles / ions
        pure_mass = precursor_moles * precursor_mass
        dopant_result = {"element": element, "isotope": dopant.isotope,
                         "isotope_label": f"{dopant.isotope or ''}{element}",
                         "oxide_formula": dopant.precursor_formula, "precursor_formula": dopant.precursor_formula,
                         "host_element": site, "host_precursor": dopant.host_precursor,
                         "target_ppm": dopant.ppm, "ppm_basis": f"{site}-site ppm",
                         "target_site_fraction": dopant.ppm / 1e6, "feed_site_fraction": feed_fraction,
                         "incorporation_fraction": dopant.incorporation, "oxide_purity": dopant.purity,
                         "dopant_atomic_mass_g_mol": atomic_mass, "dopant_ion_moles_target": target_ion_moles,
                         "dopant_ion_moles_feed": ion_moles, "oxide_moles": precursor_moles,
                         "oxide_molar_mass_g_mol": precursor_mass, "pure_oxide_mass_g": pure_mass,
                         "weighed_oxide_mass_g": pure_mass / dopant.purity}
        positive(dopant_result["weighed_oxide_mass_g"], "Dopant mass")
        warnings.extend(["Doping uses dilute substitution on all sites of the selected host element; crystallographic sites are not distinguished.",
                         "Dopant valence, charge compensation and volatile/oxygen balance after substitution are not solved.",
                         "The incorporation fraction is an empirical scalar, not a segregation model."])
    rows = []
    purities = recipe.precursor_purities or [1] * len(coefficients)
    for (formula, nominal), coefficient, purity in zip(recipe.precursors, coefficients, purities):
        precursor_moles = coefficient * moles
        pure_mass = precursor_moles * molar_mass(formula)
        weighed = pure_mass / purity
        if not math.isfinite(weighed):
            raise ValueError("Precursor mass is too large to calculate.")
        rows.append({"formula": formula, "moles": precursor_moles, "mass_g": weighed,
                     "pure_mass_g": pure_mass, "purity": purity, "molar_mass_g_mol": molar_mass(formula),
                     "stoich_coeff": coefficient, "undoped_stoich_coeff": nominal})
    total_feed = sum(row["mass_g"] for row in rows) + (dopant_result["weighed_oxide_mass_g"] if dopant_result else 0)
    positive(total_feed, "Total feed mass")
    volume = amount if basis == "volume" else (amount / recipe.density_g_cm3 if recipe.density_g_cm3 else None)
    return {"crystal_name": recipe.aliases[-1] if recipe.aliases else recipe.crystal_formula,
            "crystal_formula": recipe.crystal_formula, "density_g_cm3": recipe.density_g_cm3,
            "volume_cm3": volume, "process_factor": process_factor, "target_crystal_mass_g": mass,
            "target_crystal_moles": moles, "crystal_molar_mass_g_mol": host_molar_mass,
            "precursors": rows, "dopant": dopant_result, "byproducts": recipe.byproducts,
            "reaction": reaction_text(recipe), "note": recipe.note,
            "warnings": warnings, "recipe": recipe_to_dict(recipe),
            "dopant_note": "Charge compensation and crystal/melt segregation are not intrinsically modeled."}


def reaction_text(recipe: CrystalRecipe) -> str:
    def term(formula, coefficient):
        return (f"{coefficient:.9g} " if coefficient != 1 else "") + formula
    left = " + ".join(term(*item) for item in recipe.precursors)
    right = recipe.crystal_formula + "".join(" + " + term(*item) for item in recipe.byproducts)
    return f"{left} → {right}"


def recipe_to_dict(recipe: CrystalRecipe) -> dict:
    return {"schema_version": 1, **asdict(recipe)}


def recipe_from_dict(data: dict) -> CrystalRecipe:
    try:
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("Unsupported recipe file version.")
        recipe = CrystalRecipe(
            tuple(str(alias) for alias in data.get("aliases", [])), str(data["crystal_formula"]),
            float(data["density_g_cm3"]) if data.get("density_g_cm3") is not None else None,
            [(str(formula), float(value)) for formula, value in data["precursors"]],
            str(data.get("note", "")), data.get("substitution_precursor"),
            float(data.get("substitution_sites_per_formula_unit", 1)),
            [(str(formula), float(value)) for formula, value in data.get("byproducts", [])],
            data.get("substitution_element"), [float(value) for value in data.get("precursor_purities", [])],
        )
        validate_recipe(recipe)
        return recipe
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid recipe file: {error}") from error


def calculate_precursors(crystal_name: str, volume_cm3: float, process_factor: float = 1,
                         dopant: str | None = None, dopant_ppm: float = 0,
                         dopant_isotope: int | None = None, dopant_oxide_purity: float = 1,
                         incorporation_fraction: float = 1) -> dict:
    """Compatibility API for the original CaWO4 volume-based calculator."""
    recipe = resolve_crystal(crystal_name)
    if not math.isfinite(dopant_ppm) or dopant_ppm < 0:
        raise ValueError("Dopant ppm must be finite and nonnegative.")
    specification = None
    if dopant_ppm:
        if not dopant or not recipe.substitution_element or not recipe.substitution_precursor:
            raise ValueError("Specify a dopant and an explicit substitution site/precursor.")
        specification = DopantSpec(dopant, dopant_ppm, f"{dopant}2O3", recipe.substitution_element,
                                   recipe.substitution_precursor, dopant_isotope,
                                   dopant_oxide_purity, incorporation_fraction)
    return calculate_recipe(recipe, volume_cm3, basis="volume", process_factor=process_factor, dopant=specification)
