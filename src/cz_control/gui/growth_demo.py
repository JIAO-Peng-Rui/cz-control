"""Demo-only growth playback. No instrument methods or feedback controller.

Virtual elapsed time belongs to the session, never to a visible widget. Device
workers still publish once; the simulated snapshots are projected here before
the shared backend records/displays them.
"""

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
import re
import unicodedata
from threading import RLock
import time
from uuid import uuid4

from .runtime import BalanceSnapshot, GeneratorSnapshot, RotationSnapshot, TranslationSnapshot


def validate_trial_name(value):
    if not isinstance(value,str):raise ValueError("Enter a growth trial name.")
    value=unicodedata.normalize("NFKC",value).strip()
    if not value or len(value)>80 or any(ord(char)<32 or ord(char)==127 for char in value):
        raise ValueError("Use 1–80 characters without control characters for the trial name.")
    return value


def trial_file_stem(name,start,run_id):
    ascii_name=unicodedata.normalize("NFKD",validate_trial_name(name)).encode("ascii","ignore").decode()
    slug=re.sub(r"[^A-Za-z0-9_-]+","-",ascii_name).strip("-_")[:48] or "growth"
    return f"{start.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}-{slug}-{run_id[:8]}"


def mass_at(plan, elapsed_h):
    """Integral of the circular profile, excluding the initial seed mass."""
    remaining=max(0., elapsed_h); volume=0.
    for stage in plan.stages:
        fraction=min(1.,remaining/stage.duration_h)
        length=stage.length_mm*fraction
        a=stage.start_diameter_mm
        b=a+(stage.end_diameter_mm-a)*fraction
        volume+=math.pi*length*(a*a+a*b+b*b)/12000
        remaining-=stage.duration_h
        if remaining<=0:break
    return volume*plan.density_g_cm3


def stage_calendar(plan, start):
    rows=[];elapsed=0.
    for stage in plan.stages:
        end=elapsed+stage.duration_h
        rows.append((stage.name,start+timedelta(hours=elapsed),start+timedelta(hours=end)))
        elapsed=end
    return tuple(rows)


@dataclass(frozen=True)
class MassFit:
    slope_g_h: float
    intercept_g: float
    origin_h: float
    first_h: float
    last_h: float
    count: int
    rms_g: float

    def value(self,hours):
        return self.intercept_g+self.slope_g_h*(hours-self.origin_h)


def fit_mass(points, window_h, *, end_h=None):
    """Centred ordinary least squares using only the requested recent window."""
    if window_h<=0:raise ValueError("Fit window must be positive")
    if not points:return None
    end=points[-1][0] if end_h is None else end_h
    values=[(t,m) for t,m in points if end-window_h<=t<=end and math.isfinite(t) and math.isfinite(m)]
    if len(values)<3:return None
    origin=sum(t for t,_ in values)/len(values)
    mean=sum(m for _,m in values)/len(values)
    variance=sum((t-origin)**2 for t,_ in values)
    if variance<=1e-12:return None
    slope=sum((t-origin)*(m-mean) for t,m in values)/variance
    rms=math.sqrt(sum((m-mean-slope*(t-origin))**2 for t,m in values)/len(values))
    return MassFit(slope,mean,origin,values[0][0],values[-1][0],len(values),rms)


def diameter_from_mass_rate(rate_g_h,density_g_cm3,pulling_speed_mm_h):
    if density_g_cm3<=0 or pulling_speed_mm_h<=0:raise ValueError("Density and pulling speed must be positive")
    if not math.isfinite(rate_g_h) or rate_g_h<0:return None
    return 2*math.sqrt(1000*rate_g_h/(math.pi*density_g_cm3*pulling_speed_mm_h))


class DemoGrowthRun:
    """Bounded playback model, driven by a monotonic clock and acquisition events."""
    SCENARIOS=("Ideal growth","Slower growth","Flat mass","Noisy balance")

    def __init__(self,plan,*,baseline_g=0.,power_percent=2.,position_mm=0.,
                 speed=3600.,scenario="Ideal growth",clock=time.monotonic,start_utc=None,trial_name="Demo growth"):
        if scenario not in self.SCENARIOS:raise ValueError("Unknown demo scenario")
        if not math.isfinite(speed) or not 1<=speed<=86400:raise ValueError("Demo speed must be 1–86400×")
        self.plan=plan;self.baseline_g=float(baseline_g);self.initial_power=float(power_percent)
        self.initial_position=float(position_mm);self.speed=speed;self.scenario=scenario
        self.started_utc=start_utc or datetime.now(timezone.utc)
        self.trial_name=validate_trial_name(trial_name);self.run_id=uuid4().hex
        self.log_stem=trial_file_stem(self.trial_name,self.started_utc,self.run_id)
        self._clock=clock;self._anchor=clock();self._offset=0.;self._stopped=False;self._paused=False
        self._lock=RLock()
        self._recent=deque(maxlen=4096)
        self._overview=[];self._bucket_h=max(plan.duration_h/1024,1e-6)
        self.fit_window_h=6.
        self._outline=deque(maxlen=1024);self._last_outline_h=-1.
        self._epoch=0

    @property
    def elapsed_h(self):
        with self._lock:
            elapsed=self._offset+(0 if self._paused or self._stopped else (self._clock()-self._anchor)*self.speed/3600)
            return max(0.,min(self.plan.duration_h,elapsed))

    @property
    def active(self):
        return not self._stopped and self.elapsed_h<self.plan.duration_h

    @property
    def state(self):
        return "Completed" if self.elapsed_h>=self.plan.duration_h else "Stopped" if self._stopped else "Paused" if self._paused else "Running"

    def set_speed(self,speed):
        if not math.isfinite(speed) or not 1<=speed<=86400:raise ValueError("Demo speed must be 1–86400×")
        with self._lock:
            self._offset=self.elapsed_h;self._anchor=self._clock();self.speed=speed

    def pause(self):
        with self._lock:
            self._offset=self.elapsed_h;self._anchor=self._clock();self._paused=not self._paused

    def stop(self):
        with self._lock:
            self._offset=self.elapsed_h;self._stopped=True

    def next_stage(self):
        with self._lock:
            elapsed=self.elapsed_h;boundary=0.
            for stage in self.plan.stages:
                boundary+=stage.duration_h
                if boundary>elapsed+1e-6:break
            self._offset=min(boundary,self.plan.duration_h);self._anchor=self._clock()
            # A jump is not a measured interval; do not fit across that gap.
            self._recent.clear();self._epoch+=1

    def predicted(self,h):return mass_at(self.plan,h)

    def model_mass(self,h):
        ideal=self.predicted(h)
        if self.scenario=="Slower growth":return ideal*.82
        if self.scenario=="Flat mass":return 0.
        if self.scenario=="Noisy balance":return ideal+.08*math.sin(h*12)+.025*math.sin(h*31)
        return ideal

    def powers(self,h):
        bounded=lambda value:max(0.,min(100.,value))
        target=bounded(self.initial_power+.12*h/self.plan.duration_h)
        working=bounded(target-.003*math.sin(h*.7))
        actual=bounded(working+.008*math.sin(h*4))
        return actual,working,target

    def project(self,snapshot):
        """Replace simulator readings only; this object has no device handle."""
        with self._lock:
            h=self.elapsed_h
            actual,working,target=self.powers(h)
            if isinstance(snapshot,BalanceSnapshot):
                reading=Decimal(str(round(self.baseline_g+self.model_mass(h),3)))
                mass=float(reading)-self.baseline_g
                if self.state!="Paused" and (not self._recent or h>self._recent[-1][0]):
                    self._recent.append((h,mass))
                    sample=(h,mass,actual,working,target,self._epoch)
                    # One min and one max mass sample per fixed time bucket, plus endpoints.
                    bucket=int(h/self._bucket_h)
                    if not self._overview or self._overview[-1][0]!=bucket:
                        self._overview.append([bucket,sample,sample,sample,sample])
                    else:
                        entry=self._overview[-1];entry[4]=sample
                        if mass<entry[2][1]:entry[2]=sample
                        if mass>entry[3][1]:entry[3]=sample
                    fit=fit_mass(tuple(self._recent),self.fit_window_h,end_h=h)
                    if fit is not None and h-self._last_outline_h>=self.plan.duration_h/1024:
                        diameter=diameter_from_mass_rate(fit.slope_g_h,self.plan.density_g_cm3,self.plan.profile.pulling_speed_mm_h)
                        if diameter is not None:self._outline.append((h*self.plan.profile.pulling_speed_mm_h,diameter,self._epoch))
                        self._last_outline_h=h
                return replace(snapshot,value=reading,unit="g",stable=self.scenario!="Noisy balance")
            if isinstance(snapshot,GeneratorSnapshot):
                # Synthetic electrical readings use a unit load ratio so U*I
                # and the UI/recorded power agree. This is not a furnace model.
                from cz_control.devices.generator import RegulationMode
                actual_d,working_d,target_d=(Decimal(str(v)) for v in (actual,working,target))
                voltage=(max(Decimal(0),actual_d)*100).sqrt()
                nominal=(max(Decimal(0),working_d)*100).sqrt() if snapshot.selected_mode is RegulationMode.UDC else working_d
                return replace(snapshot,setpoint_percent=nominal,actual_power_percent=actual_d,
                               working_power_percent=working_d,calculated_power_percent=actual_d,
                               voltage_percent=voltage,current_percent=voltage,
                               ramp_target_percent=target_d,ramp_active=False,
                               load_ratio=None,load_reference=None,load_change_percent=None,
                               load_warning="",control_note="",power_basis="demo:synthetic U_percent*I_percent/100")
            if isinstance(snapshot,RotationSnapshot):
                rpm=round(self.plan.profile.rotation_rpm)
                return replace(snapshot,actual_rpm=rpm,requested_rpm=rpm,enabled=self.active)
            if isinstance(snapshot,TranslationSnapshot):
                return replace(snapshot,position_mm=Decimal(str(self.initial_position+h*self.plan.profile.pulling_speed_mm_h)),
                               velocity_mm_per_min=Decimal(str(self.plan.profile.pulling_speed_mm_h/60 if self.active else 0)))
            return snapshot

    def overview(self):
        with self._lock:
            return tuple(sorted({sample for entry in self._overview for sample in entry[1:]},key=lambda row:row[0]))

    def recent(self):
        with self._lock:return tuple(self._recent)

    def outline(self):
        with self._lock:return tuple(self._outline)
