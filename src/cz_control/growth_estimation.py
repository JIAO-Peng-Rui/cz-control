"""Passive, timestamp-based growth-rate estimation. No device or control writes.

The session feeds each acquisition once, before GUI coalescing/plot reduction.
Caller owns synchronization. These initial measurement settings are not tuned
PI gains and an available fit does not authorize physical growth regulation.
"""

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
import math


@dataclass(frozen=True, slots=True)
class GrowthSamplingSettings:
    sample_period_seconds: float = 0.5
    mass_rate_window_seconds: float = 30.0
    maximum_samples: int = 4096

    def __post_init__(self):
        if not all(not isinstance(v,bool) and isinstance(v,(int,float)) and math.isfinite(v) and v>0
                   for v in (self.sample_period_seconds,self.mass_rate_window_seconds)):
            raise ValueError("Growth sampling interval and fitting window must be finite and positive")
        if (isinstance(self.maximum_samples,bool) or not isinstance(self.maximum_samples,int)
                or not 3<=self.maximum_samples<=65536):
            raise ValueError("Invalid bounded estimator capacity")
        if not 2<=self.mass_rate_window_seconds/self.sample_period_seconds<=self.maximum_samples-2:
            raise ValueError("Sampling interval and fitting window do not fit the bounded estimator capacity")

    @property
    def readings_per_second(self):return 1/self.sample_period_seconds

    @property
    def maximum_gap_seconds(self):return 3*self.sample_period_seconds

    def record(self):
        return {"schema":1,"sample_period_seconds":self.sample_period_seconds,
                "planned_readings_per_second":self.readings_per_second,
                "mass_rate_window_seconds":self.mass_rate_window_seconds,
                "maximum_samples":self.maximum_samples,
                "fit":"centered linear least squares on original timestamped mass readings",
                "pre_smoothing_seconds":0,"maximum_gap_seconds":self.maximum_gap_seconds,
                "time_basis":"host monotonic acquisition time; actual intervals, no interpolation",
                "fresh_internal_balance_updates_verified":False,
                "physical_growth_feedback_enabled":False}


PLANNED_GROWTH_SAMPLING=GrowthSamplingSettings()
ESTIMATE_STATUS_CODES={"waiting":0,"collecting":1,"available":2,"gap":3,"invalid":4,
    "invalid_timestamp":5,"capacity_exceeded":6,"reference_changed":7,"disconnected":8,
    "stale":9,"recording_fault":10,"stopped":11}


def mass_in_grams(value,unit):
    factor={"g":Decimal(1),"kg":Decimal(1000),"mg":Decimal(".001"),
            "ug":Decimal(".000001"),"µg":Decimal(".000001")}.get(unit)
    if factor is None:raise ValueError(f"Unsupported balance unit: {unit}")
    mass=Decimal(str(value))*factor
    if not mass.is_finite():raise ValueError("Invalid balance mass")
    return mass


@dataclass(frozen=True, slots=True)
class MassRateEstimate:
    status: str = "waiting"
    count: int = 0
    span_seconds: float = 0.0
    slope_g_h: float | None = None
    rms_g: float | None = None
    fitted_mass_g: Decimal | None = None
    observed_readings_per_second: float | None = None
    maximum_gap_seconds: float = 0.0
    age_seconds: float | None = None
    first_sequence: int | None = None
    last_sequence: int | None = None
    first_acquired_utc: datetime | None = None
    last_acquired_utc: datetime | None = None


class RollingMassEstimator:
    def __init__(self,settings=PLANNED_GROWTH_SAMPLING):
        self.settings=settings
        self._points=deque(maxlen=settings.maximum_samples)
        self.invalidate("waiting")

    def invalidate(self,status="invalid"):
        self._points.clear();self._warm_start=None;self._last_time=None
        self._result=MassRateEstimate(status=status)

    def update(self,*,seconds,mass_g,sequence,acquired_utc):
        if (seconds is None or not math.isfinite(seconds) or not mass_g.is_finite() or not math.isfinite(float(mass_g))
                or not isinstance(acquired_utc,datetime) or acquired_utc.tzinfo is None):
            self.invalidate("invalid");return self._result
        if self._last_time is not None and seconds<=self._last_time:
            self.invalidate("invalid_timestamp");return self._result
        state="collecting"
        if self._last_time is not None and seconds-self._last_time>self.settings.maximum_gap_seconds:
            self.invalidate("gap");state="gap"
        cutoff=seconds-self.settings.mass_rate_window_seconds
        while self._points and self._points[0][0]<cutoff:self._points.popleft()
        if len(self._points)==self.settings.maximum_samples:
            # Never silently replace a full time window with a shorter one.
            self.invalidate("capacity_exceeded");state="capacity_exceeded"
        if self._warm_start is None:self._warm_start=seconds
        self._last_time=seconds
        self._points.append((seconds,mass_g,sequence,acquired_utc))
        points=self._points;first=points[0];last=points[-1];count=len(points)
        span=last[0]-first[0]
        largest_gap=max((b[0]-a[0] for a,b in zip(points,list(points)[1:])),default=0.)
        slope=rms=fitted=None
        if count>=3:
            # Subtract mass as Decimal first, preserving small changes on a
            # large gross load. Centre time to avoid large-clock cancellation.
            times=[p[0]-first[0] for p in points]
            masses=[float(p[1]-first[1]) for p in points]
            mean_t=math.fsum(times)/count;mean_m=math.fsum(masses)/count
            variance=math.fsum((t-mean_t)**2 for t in times)
            if not math.isfinite(variance) or variance<=0:
                self.invalidate("invalid_timestamp");return self._result
            rate=math.fsum((t-mean_t)*(m-mean_m) for t,m in zip(times,masses))/variance
            slope=rate*3600
            rms=math.sqrt(math.fsum((m-mean_m-rate*(t-mean_t))**2 for t,m in zip(times,masses))/count)
            fitted=first[1]+Decimal(str(mean_m+rate*(span-mean_t)))
            if not all(math.isfinite(v) for v in (slope,rms)):
                self.invalidate("invalid");return self._result
            if (seconds-self._warm_start>=self.settings.mass_rate_window_seconds and
                    span>=self.settings.mass_rate_window_seconds-self.settings.maximum_gap_seconds):
                state="available"
        self._result=MassRateEstimate(state,count,span,slope,rms,fitted,
            (count-1)/span if span else None,largest_gap,0.,first[2],last[2],first[3],last[3])
        return self._result

    def snapshot(self,now):
        if self._last_time is None:return self._result
        age=now-self._last_time
        if not math.isfinite(age) or age<0:return replace(self._result,status="invalid_timestamp",age_seconds=None)
        return replace(self._result,age_seconds=age,
            status="stale" if age>self.settings.maximum_gap_seconds else self._result.status)

    def trends(self):
        result=self._result
        values={"mass_fit_status":ESTIMATE_STATUS_CODES[result.status],"mass_fit_count":result.count,
                "mass_fit_span_s":result.span_seconds,"mass_fit_max_gap_s":result.maximum_gap_seconds}
        if result.slope_g_h is not None:values["mass_rate_g_h"]=result.slope_g_h
        if result.rms_g is not None:values["mass_fit_rms_g"]=result.rms_g
        return values
