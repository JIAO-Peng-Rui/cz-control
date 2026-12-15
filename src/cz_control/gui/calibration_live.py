"""Live calibration observations, independent of PID and of historical review."""

import math

from cz_control.growth_profiles import plan_from_document
from .growth_demo import fit_mass, mass_at
from .runtime import BalanceSnapshot, GeneratorSnapshot, TranslationSnapshot


def equivalent_height(plan,height_mm,delta_mass_g):
    """Mass-equivalent recipe coordinate only, never a measured height."""
    total=sum(s.length_mm for s in plan.stages)
    target=mass_at(plan,height_mm/plan.profile.pulling_speed_mm_h)+delta_mass_g
    clipped=target<0 or target>plan.target_mass_g
    low,high=0.,total
    for _ in range(48):
        middle=(low+high)/2
        if mass_at(plan,middle/plan.profile.pulling_speed_mm_h)<target:low=middle
        else:high=middle
    return (low+high)/2,clipped


def live_observations(backend,*,fit_seconds=300,max_age_s=5.):
    readings,states,sequences,now,epochs,_ready=backend.trial_readings()
    result={"fresh":{},"ages":{},"monitoring":False,"recording":backend.recorder.status.running and not bool(backend.recorder.status.fault),
            "regulation_active":bool(getattr(backend,"regulation_active",False)),"reference_epochs":epochs,
            "recording_id":backend.session_id,"mass_g":None,"position_mm":None,"generator":None,
            "mass_slope_g_h":None,"fit_rms_g":None,"balance_stable":False}
    for device in ("balance","translation","generator"):
        event=readings.get(device);state=states.get(device)
        age=now-event.monotonic_s if event is not None and event.monotonic_s is not None else math.inf
        fresh=(0<=age<=max_age_s and state is not None and state.kind=="reading"
               and event.monotonic_s > _ready.get(device, -math.inf))
        result["fresh"][device]=fresh;result["ages"][device]=age
        if not fresh:continue
        if isinstance(event.payload,BalanceSnapshot):
            scale={"g":1.,"kg":1000.,"mg":.001,"ug":.000001,"µg":.000001}.get(event.payload.unit)
            if scale is not None:
                result["mass_g"]=float(event.payload.value)*scale;result["balance_stable"]=event.payload.stable
        elif isinstance(event.payload,TranslationSnapshot):
            result["position_mm"]=float(event.payload.position_mm)
            result["velocity_mm_per_min"]=float(event.payload.velocity_mm_per_min)
        elif isinstance(event.payload,GeneratorSnapshot):result["generator"]=event.payload
    result["monitoring"]=all(result["fresh"].values()) and all(result[k] is not None for k in ("mass_g","position_mm","generator"))
    if result["mass_g"] is not None:
        # Acquisition timestamps and bounded shared samples, not another sampler.
        history=backend.calibration_mass_history(sequences["balance"])
        event=readings["balance"]
        end=(event.monotonic_s-backend.started_monotonic)/3600
        points=tuple((t/3600,m) for t,m in history if (end-fit_seconds/3600)*3600<=t<=end*3600)
        fit=fit_mass(points,fit_seconds/3600,end_h=end)
        if fit is not None:
            result["mass_slope_g_h"]=fit.slope_g_h;result["fit_rms_g"]=fit.rms_g
    return result


def anchor_for_height(review,height,live):
    if live["mass_g"] is None:return None
    total=sum(s.length_mm for s in plan_from_document(review["state"]["settings"]["plan"]).stages)
    if not math.isfinite(height) or not 0<=height<total:raise ValueError("Select a finite recipe height inside the profile")
    return dict(height_mm=float(height),mass_g=live["mass_g"],reference_epochs=dict(live["reference_epochs"]),
                recording_id=live["recording_id"],review_hash=review["hash"])


def mass_marker(review,anchor,live):
    if anchor is None or live["mass_g"] is None:return None
    if anchor["review_hash"]!=review["hash"] or anchor["recording_id"]!=live["recording_id"] or anchor["reference_epochs"]!=live["reference_epochs"]:
        return None
    plan=plan_from_document(review["state"]["settings"]["plan"])
    delta=live["mass_g"]-anchor["mass_g"]
    height,clipped=equivalent_height(plan,anchor["height_mm"],delta)
    return dict(height_mm=height,delta_mass_g=delta,clipped=clipped,
                interpretation="Mass-equivalent model marker; not measured axial height")
