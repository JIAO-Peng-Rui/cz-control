"""Bounded, read-only reconstruction for manual vertical profile alignment.

This estimates circular-equivalent width from mass change per measured pull
distance. It cannot establish attachment, asymmetry or a unique recipe phase.
No synthetic outline is substituted when there is insufficient evidence.
"""

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
import json
import hashlib
import math
from pathlib import Path
import sqlite3

from cz_control.growth_profiles import finite_number, plan_from_document
from .trial_journal import digest, read_trial_records, validate_linked_history
from .alignment_safety import AlignmentGuard

INCIDENTS=("Software / UI interruption", "Telemetry interruption; contact verified", "Reviewed phase-reference correction")


def observation_rows(db,watermark,since_utc):
    return db.execute("SELECT sequence,utc,elapsed_s,device,kind,payload_json FROM events WHERE sequence<=? "
        "AND utc>=? AND (device IN ('balance','translation','generator') OR (device='growth' AND kind LIKE 'trial_%')) "
        "ORDER BY elapsed_s,sequence",(watermark,since_utc))


def hash_row(hasher,row):
    hasher.update(json.dumps(tuple(row),ensure_ascii=True,allow_nan=False,separators=(",",":")).encode("utf-8"))
    hasher.update(b"\n")


def verify_reconstruction(reconstruction):
    expected={k:v for k,v in reconstruction.items() if k!="hash"}
    if reconstruction.get("hash")!=digest(expected):raise ValueError("Shape review changed; reconstruct it again")
    for source in reconstruction["sources"]:
        with closing(sqlite3.connect(Path(source["path"]).as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            db.execute("BEGIN")
            session=json.loads(db.execute("SELECT value FROM metadata WHERE key='session'").fetchone()[0])
            if session["session_id"]!=source["recording_id"]:raise ValueError("Shape source recording identity changed")
            hasher=hashlib.sha256()
            for row in observation_rows(db,source["through_sequence"],source["since_utc"]):
                hash_row(hasher,row)
            if hasher.hexdigest()!=source["observations_hash"]:raise ValueError("Shape source measurements changed; reconstruct it again")
            # Verify only the appended interval, continuing from the reviewed
            # high-water position. The live guard also covers unflushed data.
            guard = AlignmentGuard(source.get("peak_position_mm", reconstruction["tip_position_mm"]))
            for device, kind, raw in db.execute(
                    "SELECT device,kind,payload_json FROM events WHERE sequence>? "
                    "AND (device IN ('translation','generator','balance') OR kind='trial_started') "
                    "ORDER BY sequence", (source["through_sequence"],)):
                if kind == "trial_started":
                    break
                issue = guard.observe(device, kind, json.loads(raw))
                if issue:
                    raise ValueError(f"Recorded {issue.replace('_', ' ')} since shape review. Start a fresh attempt.")


def planned_width(plan,height):
    z=0.
    for stage in plan.stages:
        if height<=z+stage.length_mm:
            fraction=max(0,min(1,(height-z)/stage.length_mm))
            return stage.start_diameter_mm+(stage.end_diameter_mm-stage.start_diameter_mm)*fraction
        z+=stage.length_mm
    return 0.


def shifted_outline(points,offset_mm):
    """Only translate height. Never resize widths or edit source points."""
    return tuple({**point,"recipe_height_mm":point["height_mm"]+offset_mm} for point in points)


def alignment_at(plan,reconstruction,recipe_height_mm):
    height=finite_number(recipe_height_mm,"recipe height")
    total=sum(s.length_mm for s in plan.stages)
    if not 0<=height<total:raise ValueError("Choose a recipe height below the completed profile")
    if not reconstruction["points"]:raise ValueError("No reliable mass-derived shape is available; review the data or start fresh")
    if reconstruction.get("unsafe_history"):
        raise ValueError("Recorded reference change, reverse motion or equipment fault: use a fresh attempt, not shape alignment")
    offset=height-reconstruction["physical_tip_mm"]
    latest=reconstruction["points"][-1]
    compared_height=latest["height_mm"]+offset
    width=planned_width(plan,compared_height) if 0<=compared_height<=total else None
    stage="";z=0.
    for section in plan.stages:
        if height<z+section.length_mm:
            stage=section.name;break
        z+=section.length_mm
    return dict(method="manual-vertical-translation-v1",offset_mm=offset,
                recipe_height_mm=height,physical_tip_mm=reconstruction["physical_tip_mm"],
                tip_position_mm=reconstruction["tip_position_mm"],stage=stage,
                latest_estimate_height_mm=compared_height,
                estimated_width_mm=latest["diameter_mm"],planned_width_mm=width,
                width_difference_mm=latest["diameter_mm"]-width if width is not None else None,
                width_fit_rms_g=latest["rms_g"],
                ambiguous_constant_width=bool(width is not None and abs(planned_width(plan,min(total,compared_height+.1))-
                    planned_width(plan,max(0,compared_height-.1)))<1e-9),
                reconstruction_hash=reconstruction["hash"],fit_seconds=reconstruction["fit_seconds"],
                point_count=len(reconstruction["points"]),sources=reconstruction["sources"])


@dataclass
class SectionFit:
    n: int=0
    t: float=0.
    z: float=0.
    m: float=0.
    tt: float=0.
    tz: float=0.
    zz: float=0.
    zm: float=0.
    mm: float=0.
    first_t: float=0.
    last_t: float=0.
    first_sequence: int=0
    last_sequence: int=0

    def add(self,t,z,m,sequence):
        if not self.n:self.first_t=t;self.first_sequence=sequence
        self.n+=1;dt=t-self.t;dz=z-self.z;dm=m-self.m
        self.t+=dt/self.n;self.z+=dz/self.n;self.m+=dm/self.n
        self.tt+=dt*(t-self.t);self.tz+=dt*(z-self.z)
        self.zz+=dz*(z-self.z);self.zm+=dz*(m-self.m);self.mm+=dm*(m-self.m)
        self.last_t=t;self.last_sequence=sequence

    def point(self,density,speed,window_s,epoch):
        if self.n<5 or self.last_t-self.first_t<window_s*.5 or self.tt<=0 or self.zz<=1e-12:return None
        pulling=self.tz/self.tt*3600
        if not speed*.5<=pulling<=speed*1.5:return None
        mass_per_mm=self.zm/self.zz
        if mass_per_mm<=0:return None
        diameter=2*math.sqrt(1000*mass_per_mm/(math.pi*density))
        rms=math.sqrt(max(0,self.mm-self.zm*self.zm/self.zz)/self.n)
        if not all(math.isfinite(v) for v in (diameter,rms)):return None
        return dict(height_mm=self.z,diameter_mm=diameter,rms_g=rms,count=self.n,epoch=epoch,
                    pulling_speed_mm_h=pulling,first_sequence=self.first_sequence,last_sequence=self.last_sequence)


def reconstruction_sources(review,extra_path=None):
    """Find validated source sessions. Never follow arbitrary links without bounds."""
    root=next((r for r in read_trial_records(review["path"]) if r["trial_id"]==review["trial_id"]),None)
    if root is None or root["hash"]!=review["hash"]:raise ValueError("Trial reference changed; reload it before reconstructing")
    validate_linked_history(root)
    paths=[];pending=[root];seen=set()
    while pending:
        record=pending.pop();path=str(Path(record["path"]).resolve())
        if path in seen:continue
        if len(seen)>=32:raise ValueError("Too many linked source sessions")
        if record["health"].get("fault") or record["health"].get("rejected",0):raise ValueError("Source recording is incomplete")
        seen.add(path);paths.append(path)
        for link in record.get("links",()):
            pending.append(next(r for r in read_trial_records(link["path"]) if r["trial_id"]==review["trial_id"]))
    if extra_path is not None:
        extra=str(Path(extra_path).resolve())
        if extra not in seen:paths.append(extra)
    return paths


def reconstruct_profile(review,*,fit_seconds=3600,max_points=512,extra_path=None):
    """Stream full-resolution observations into fixed-size spatial buckets.

    Each independent time section fits all its valid samples. Stops, faults,
    reference changes, stale position pairing, reverse motion and missing data
    break the section. There is no interpolation across a gap or stopped pull.
    """
    seconds=finite_number(fit_seconds,"shape fitting period")
    if not 60<=seconds<=86400:raise ValueError("Shape fitting period must be 60–86400 seconds")
    if type(max_points) is not int or not 16<=max_points<=2048:raise ValueError("Shape point limit must be 16–2048")
    paths=reconstruction_sources(review,extra_path)
    state=review["state"];plan=plan_from_document(state["settings"]["plan"])
    if state["settings"]["geometry"]["model"]!="circular-v1":raise ValueError("Unsupported reconstruction geometry")
    origin=float(state["original_baseline"]["motor_position_mm"])
    low,high=state["settings"]["translation_limits_mm"]
    sources=[];headers=[]
    for path in paths:
        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            session=json.loads(db.execute("SELECT value FROM metadata WHERE key='session'").fetchone()[0])
            if session["simulation"]!=state["settings"]["simulation"]:raise ValueError("Demo and physical histories cannot be mixed")
            watermark=db.execute("SELECT COALESCE(MAX(sequence),0) FROM events").fetchone()[0]
            # Stop before a different named trial starts; retain pause/downtime readings.
            for seq,raw in db.execute("SELECT sequence,payload_json FROM events WHERE device='growth' AND kind='trial_started' AND sequence<=? ORDER BY sequence",(watermark,)):
                event=json.loads(raw)
                if event["trial_id"]!=review["trial_id"] and event["utc"]>=state["original_baseline"]["captured_utc"]:
                    watermark=min(watermark,seq-1);break
            headers.append((session["started_utc"],path,session,watermark))
    buckets={};rejected=Counter();unsafe=Counter();epoch=0;tip=None
    guard = AlignmentGuard(origin)
    for _utc,path,session,watermark in sorted(headers):
        source=dict(path=path,recording_id=session["session_id"],through_sequence=watermark,
                    since_utc=state["original_baseline"]["captured_utc"])
        sources.append(source)
        fit=SectionFit();position=None;last_pair=None;bucket=None;epoch+=1

        def flush():
            point=fit.point(plan.density_g_cm3,plan.profile.pulling_speed_mm_h,seconds,epoch)
            if point is None:
                if fit.n:rejected["insufficient_or_invalid_fit"]+=1
                return
            physical=point["height_mm"]
            slot=max(0,min(max_points-1,int((physical+origin-low)/(high-low)*max_points)))
            point["recording_id"]=session["session_id"]
            # Reversals are separate epochs; an earlier path is never joined to a later one.
            buckets[slot]=point

        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            db.execute("PRAGMA query_only=ON");db.execute("PRAGMA cache_size=-2048");db.execute("PRAGMA temp_store=FILE")
            hasher=hashlib.sha256()
            for row in observation_rows(db,watermark,source["since_utc"]):
                hash_row(hasher,row)
                seq,utc,t,device,kind,raw=row
                data=json.loads(raw)
                issue = guard.observe(device, kind, data)
                if issue:
                    unsafe[issue] += 1
                if kind!="reading":
                    if kind in {"error","state","command_requested","trial_calibrated","trial_review_stopped"}:
                        flush();fit=SectionFit();bucket=None;last_pair=None;epoch+=1;position=None
                        rejected["state_or_reference_boundary"]+=1
                    continue
                if device=="generator":
                    continue
                if device=="translation":
                    p=float(data["position_mm"]);v=float(data["velocity_mm_per_min"])*60
                    safety=data.get("limit_status") or {}
                    if not all(math.isfinite(x) for x in (p,v)) or data["error_code"] or safety.get("latched") or not low<=p<=high:
                        position=None;flush();fit=SectionFit();bucket=None;last_pair=None;epoch+=1
                        rejected["invalid_position"]+=1;continue
                    position=(t,p,v)
                    tip=p
                    continue
                factor={"g":1.,"kg":1000.,"mg":.001,"ug":.000001,"µg":.000001}.get(data["unit"])
                valid=(factor is not None and data["stable"] and position is not None and 0<=t-position[0]<=3
                       and plan.profile.pulling_speed_mm_h*.5<=position[2]<=plan.profile.pulling_speed_mm_h*1.5)
                mass=float(data["value"])*factor if factor is not None else float("nan")
                if not valid or not math.isfinite(mass):
                    flush();fit=SectionFit();bucket=None;last_pair=None;epoch+=1
                    rejected["unpaired_unstable_or_not_pulling"]+=1;continue
                p=position[1]
                if last_pair is not None:
                    dt=t-last_pair[0];dz=p-last_pair[1]
                    if dt<=0 or dt>max(10.,min(seconds/4,60.)) or dz<-.00001 or dz>plan.profile.pulling_speed_mm_h/3600*dt*2+.001:
                        flush();fit=SectionFit();bucket=None;epoch+=1;rejected["gap_or_position_jump"]+=1
                current_bucket=int(t//seconds)
                if bucket is not None and current_bucket!=bucket:
                    flush();fit=SectionFit()
                bucket=current_bucket;fit.add(t,p-origin,mass,seq);last_pair=(t,p)
            flush()
            source["observations_hash"]=hasher.hexdigest()
            source["peak_position_mm"] = str(guard.peak)
    points=tuple(sorted(buckets.values(),key=lambda p:p["height_mm"]))
    result=dict(schema=1,method="mass-per-measured-pull-distance-v1",fit_seconds=seconds,max_points=max_points,
                points=points,sources=sources,rejected_sections=dict(rejected),
                unsafe_history=dict(unsafe),
                tip_position_mm=tip,physical_tip_mm=tip-origin if tip is not None else None,
                limitations="Circular-equivalent width; fit-window midpoint, not instantaneous tip. No asymmetry, buoyancy or melt-level correction.")
    result["hash"]=digest(result)
    return result
