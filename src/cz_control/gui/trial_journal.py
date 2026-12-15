"""Append-only trial references. No controller, device handles or GUI lifetime.

All mutations run on a caller's background task and commit through the session's
single recorder. Measurement events remain untouched. Calibration never replays
outputs, resets a motor counter or certifies that seed/melt contact exists.
"""

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from importlib.metadata import version
import json
import math
from pathlib import Path
import sqlite3
from threading import Lock, RLock
from uuid import uuid4

from cz_control.growth_profiles import finite_number, plan_from_document
from .growth_demo import mass_at, validate_trial_name
from .runtime import BalanceSnapshot, GeneratorSnapshot, TranslationSnapshot

CHARGE_BASES=("Host-equivalent mass", "Raw precursor mixture", "Calcined charge")
LEGACY_GEOMETRY={"model":"circular-v1", "area_coefficient":math.pi/4,
          "reported_width":"circular/equivalent-area diameter",
          "pulling_axis":"c", "legacy_width_interpretation":"corner-to-corner, provisional",
          "faceting_correction_applied":False}
# New metadata reflects the confirmed convention. Keep the original descriptor
# available for hash-preserving validation and continuation of existing trials.
GEOMETRY = dict(LEGACY_GEOMETRY, metadata_version=2,
                legacy_width_interpretation="circular/equivalent-area diameter")
MAX_JOURNAL_EVENTS=10000


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=True,allow_nan=False,separators=(",",":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def utc_now():return datetime.now(timezone.utc).isoformat()


def bounded_text(value,label,limit=2000):
    value=str(value).strip()
    if len(value)>limit or any(ord(c)<32 and c not in "\n\t" for c in value):
        raise ValueError(f"{label} is too long or contains control characters")
    return value


def validate_limits(limits):
    if limits is None or len(limits)!=2:raise ValueError("Calibrated translation limits are required")
    lo,hi=(finite_number(v,"translation limit") for v in limits)
    if lo>=hi:raise ValueError("Invalid calibrated translation limits")
    return [lo,hi]


def fresh_snapshot(backend,*,max_age_s=5.,max_skew_s=3.):
    from .backend import json_value
    readings,states,sequences,now,epochs,ready_after=backend.trial_readings()
    ages=[];result={"captured_utc":utc_now(),"recording_file":backend.recorder.path.name,"recording_id":backend.session_id,
                    "growth_sampling":backend.growth_sampling.record(),
                    "readings":{},"reference_epochs":epochs}
    for device,cls in (("balance",BalanceSnapshot),("translation",TranslationSnapshot),("generator",GeneratorSnapshot)):
        event=readings.get(device)
        if event is None or not isinstance(event.payload,cls):raise ValueError(f"A fresh {device} reading is required")
        state=states.get(device)
        if state is None or state.kind!="reading":raise ValueError(f"{device} is disconnected or reporting an error")
        if event.monotonic_s is None:raise ValueError(f"{device} has no acquisition timestamp")
        if event.monotonic_s<=ready_after.get(device,float("-inf")):
            raise ValueError("Wait for the tare/motor-reference operation to finish and new readings to arrive")
        age=now-event.monotonic_s
        if not 0<=age<=max_age_s:raise ValueError(f"{device} reading is stale; wait for fresh measurements")
        ages.append(age)
        result["readings"][device]={"sequence":sequences[device],"utc":event.received_at.isoformat(),
                                    "monotonic_s":event.monotonic_s,"payload_hash":digest(json_value(event.payload))}
    if max(ages)-min(ages)>max_skew_s:raise ValueError("Measurement timestamps are too far apart")
    balance=readings["balance"].payload;translation=readings["translation"].payload;generator=readings["generator"].payload
    factor={"g":Decimal(1),"kg":Decimal(1000),"mg":Decimal(".001"),"ug":Decimal(".000001"),"µg":Decimal(".000001")}.get(balance.unit)
    if factor is None or not balance.stable:raise ValueError("Wait for a stable balance reading in supported mass units")
    mass=balance.value*factor
    if not mass.is_finite():raise ValueError("Invalid balance reading")
    if translation.error_code or abs(translation.velocity_mm_per_min)>Decimal("0.000001"):
        raise ValueError("Stop translation and clear its error before calibrating")
    safety=translation.limit_status
    if not backend.simulation and (safety is None or safety.configuration is None or not safety.configuration.correct or not safety.allows(1)):
        raise ValueError("Verify translation hardware limits and clear the upward interlock before calibrating")
    if generator.output_interlock:
        raise ValueError("Generator interlock requires review. A new reference cannot be saved.")
    if generator.fault_count or generator.fault_number or generator.ramp_active:
        raise ValueError("Clear generator faults and hold its ramp before calibrating")
    actual=generator.actual_control_power_percent
    working=generator.working_control_power_percent
    target=generator.target_power_percent
    if any(v is None for v in (actual,working,target)):
        raise ValueError("Complete power-basis feedback is required; UDC voltage cannot substitute for power")
    values=(translation.position_mm,actual,working,target,generator.actual_power_percent,generator.setpoint_percent)
    if not all(math.isfinite(float(v)) for v in values):raise ValueError("Invalid position or power reading")
    result.update(mass_g=str(mass),motor_position_mm=str(translation.position_mm),
                  power_signal_schema=2,power_basis=generator.power_basis,
                  actual_power_percent=str(actual),working_power_percent=str(working),
                  working_setpoint_percent=str(working),target_power_percent=str(target),
                  generator_pdc_percent=str(generator.actual_power_percent),
                  generator_nominal_percent=str(generator.setpoint_percent),
                  generator_nominal_quantity={"UDC":"voltage","PDC":"power","IDC":"current"}.get(generator.selected_mode.name,"unknown"),
                  voltage_percent=str(generator.voltage_percent) if generator.voltage_percent is not None else None,
                  current_percent=str(generator.current_percent) if generator.current_percent is not None else None,
                  generator_mode=generator.selected_mode.name,operating_state=generator.operating_state.name,
                  translation_safety=json_value(safety))
    return result


def recalibration_preview(state,height_mm,snapshot,limits,*,margin_mm=1.):
    plan=plan_from_document(state["settings"]["plan"])
    height=finite_number(height_mm,"recipe height")
    total=sum(s.length_mm for s in plan.stages)
    if not 0<=height<total:raise ValueError("Select a recipe height below the completed profile")
    limits=validate_limits(limits)
    if limits!=state["settings"]["translation_limits_mm"]:
        raise ValueError("Translation reference/limits changed; reconcile the motor calibration before proceeding")
    anchor=state["reference"]["snapshot"]
    if snapshot["recording_id"]==anchor["recording_id"] and snapshot["reference_epochs"]!=anchor["reference_epochs"]:
        raise ValueError("A tare or motor-zero change invalidated the saved references; start a fresh trial")
    margin=finite_number(margin_mm,"travel margin")
    if margin<1:raise ValueError("Travel margin must be at least 1 mm")
    position=finite_number(snapshot["motor_position_mm"],"motor position")
    remaining=total-height
    if not limits[0]<=position<=limits[1] or position+remaining+margin>limits[1]:
        raise ValueError(f"Insufficient calibrated upward travel: need {remaining+margin:.2f} mm including margin")
    mass=Decimal(snapshot["mass_g"]);baseline=Decimal(state["original_baseline"]["mass_g"])
    past=state.get("stop_anchor") or state["reference"]["snapshot"]
    remaining_mass=plan.target_mass_g-mass_at(plan,height/plan.profile.pulling_speed_mm_h)
    old_reference=state["reference"]
    physical_height=old_reference["physical_height_mm"]+position-float(old_reference["snapshot"]["motor_position_mm"])
    boundaries=[];z=0.
    applied=datetime.fromisoformat(snapshot["captured_utc"])
    for stage in plan.stages:
        end=z+stage.length_mm
        if end>height:
            starts=max(0,z-height)/plan.profile.pulling_speed_mm_h;finishes=(end-height)/plan.profile.pulling_speed_mm_h
            boundaries.append({"stage":stage.name,"starts_in_h":starts,"finishes_in_h":finishes,
                               "starts_utc":(applied+timedelta(hours=starts)).isoformat(),
                               "finishes_utc":(applied+timedelta(hours=finishes)).isoformat()})
        z=end
    return dict(recipe_height_mm=height,physical_height_mm=physical_height,
                remaining_height_mm=remaining,remaining_hours=remaining/plan.profile.pulling_speed_mm_h,
                remaining_geometry_mass_g=remaining_mass,
                revised_final_grown_mass_g=float(mass-baseline)+remaining_mass,
                mass_change_since_stop_g=str(mass-Decimal(past["mass_g"])),
                mass_reference_offset_g=float(mass)-mass_at(plan,height/plan.profile.pulling_speed_mm_h),
                travel_margin_mm=margin,stage_schedule=boundaries)


def read_trial_records(path):
    """Read-only, bounded journal review. Called off Tk, never resumes outputs."""
    path=Path(path).resolve()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.execute("PRAGMA query_only=ON");db.execute("PRAGMA cache_size=-2048")
        session=db.execute("SELECT value FROM metadata WHERE key='session'").fetchone()
        if session is None:raise ValueError("Not a CZ recording")
        session=json.loads(session[0])
        # One SQLite snapshot gives a consistent journal and health view.
        db.execute("BEGIN")
        rows=db.execute("SELECT sequence,payload_json FROM events WHERE device='growth' AND kind LIKE 'trial_%' "
                        "ORDER BY sequence LIMIT ?",(MAX_JOURNAL_EVENTS+1,))
        health=db.execute("SELECT value FROM metadata WHERE key='recording_health'").fetchone()
        health=json.loads(health[0]) if health else {}
        clean=db.execute("SELECT value FROM metadata WHERE key='clean_shutdown'").fetchone()
        clean=json.loads(clean[0]) if clean else False
        trials={}
        for count,(sequence,raw) in enumerate(rows,1):
            if count>MAX_JOURNAL_EVENTS:raise ValueError("Journal exceeds the supported review limit; archive this session")
            if len(raw.encode("utf-8"))>65536:raise ValueError("Oversized trial record")
            event=json.loads(raw);claimed=event.pop("hash",None)
            if event.get("schema")!=1 or claimed!=digest(event):raise ValueError("Trial journal checksum mismatch")
            identifier=event["trial_id"];previous=trials.get(identifier)
            if previous is None and len(trials)>=100:raise ValueError("Too many trials in one recording; archive this session")
            if previous is None:
                source=event.get("source")
                if event["revision"]!=1 and not (source and source.get("hash")==event.get("previous_hash")
                        and source.get("revision")==event["revision"]-1 and source.get("trial_id")==identifier):
                    raise ValueError("Missing trial history link")
            elif event["revision"]!=previous["revision"]+1 or event.get("previous_hash")!=previous["hash"]:
                raise ValueError("Broken trial journal chain")
            state=event["state"]
            if digest(state["settings"])!=event["settings_hash"]:raise ValueError("Trial settings checksum mismatch")
            if previous is not None and event["settings_hash"]!=previous["settings_hash"]:
                raise ValueError("Frozen trial settings changed")
            if state["settings"]["geometry"] not in (GEOMETRY, LEGACY_GEOMETRY):raise ValueError("Unsupported trial geometry model")
            plan_from_document(state["settings"]["plan"])
            # Confirm that anchor references still identify the original raw
            # acquisition records, including their exact payloads and times.
            unsafe_reference = bool(previous and previous.get("unsafe_reference"))
            for snapshot in (state["original_baseline"],state["reference"]["snapshot"],state.get("stop_anchor")):
                if snapshot is None or snapshot["recording_id"]!=session.get("session_id"):continue
                for device,reference in snapshot["readings"].items():
                    row=db.execute("SELECT device,kind,utc,payload_json FROM events WHERE sequence=?",(reference["sequence"],)).fetchone()
                    if (row is None or row[:3]!=(device,"reading",reference["utc"])
                            or digest(json.loads(row[3]))!=reference["payload_hash"]):
                        raise ValueError("A referenced measurement is missing or modified")
                    if device == "generator":
                        raw_generator = json.loads(row[3])
                        if (raw_generator.get("output_interlock") or raw_generator.get("fault_count")
                                or raw_generator.get("fault_number")):
                            unsafe_reference = True
            links=list(previous.get("links",())) if previous else []
            if event.get("source"):links.append(event["source"])
            if len(links)>32:raise ValueError("Too many linked sources")
            trials[identifier]={**event,"hash":claimed,"sequence":sequence,"path":str(path),"health":health,"links":links,
                                "clean_shutdown":clean, "unsafe_reference":unsafe_reference}
        if not trials:raise ValueError("This file has no named trial records; legacy measurements remain readable in Recorded history")
        return tuple(trials.values())


def validate_linked_history(record,seen=None):
    """Require the linked original evidence, not just a copied baseline value."""
    # Earlier versions allowed a latched trip at the original baseline.
    # Preserve the journal for review, but do not reuse that reference.
    if record.get("unsafe_reference"):
        raise ValueError("A saved generator reference had a fault or interlock. Start a fresh attempt.")
    seen=set() if seen is None else seen
    key=(str(Path(record["path"]).resolve()),record["trial_id"],record["hash"])
    if key in seen:raise ValueError("Cyclic trial history link")
    if len(seen)>=32:raise ValueError("Too many linked recording sessions")
    seen.add(key)
    for link in record.get("links",()):
        parent=next((r for r in read_trial_records(link["path"]) if r["trial_id"]==link["trial_id"]),None)
        if parent is None or parent["hash"]!=link["hash"]:raise ValueError("Linked trial history changed; reconcile it before proceeding")
        if parent["health"].get("fault") or parent["health"].get("rejected",0):raise ValueError("Linked recording is incomplete")
        validate_linked_history(parent,seen)


class TrialJournal:
    def __init__(self,backend):
        self.backend=backend;self._lock=RLock();self._state_lock=Lock();self._current=None

    @property
    def current(self):
        with self._state_lock:return deepcopy(self._current)

    def _write(self,kind,state,previous=None,*,reason="",source=None,trial_id=None):
        if self.backend.fault:raise RuntimeError("Recording is unhealthy; trial changes are blocked")
        event=dict(schema=1,kind=kind,event_id=uuid4().hex,trial_id=trial_id or previous["trial_id"],
                   revision=previous["revision"]+1 if previous else 1,
                   previous_hash=previous["hash"] if previous else None,
                   utc=utc_now(),settings_hash=digest(state["settings"]),state=deepcopy(state),
                   reason=bounded_text(reason,"Reason"),source=source)
        event["hash"]=digest(event)
        sequence=self.backend.append_trial_event(event)
        event.update(sequence=sequence,path=str(self.backend.recorder.path))
        with self._state_lock:self._current=event
        return deepcopy(event)

    def start(self,plan,*,name,limits,loaded_charge_g=None,charge_basis=None,device_settings=None,operator="",notes="",attached=False):
        with self._lock:
            if self.backend.regulation_active:raise ValueError("Stop automatic regulation before changing the trial reference")
            if self._current and self._current["state"]["status"]!="ended":raise ValueError("Finish the current named trial first")
            if not attached:raise ValueError("Confirm stable seed/melt contact before recording a trial")
            if loaded_charge_g is not None:
                if charge_basis not in CHARGE_BASES:raise ValueError("Select the loaded charge mass basis")
                charge=finite_number(loaded_charge_g,"actual loaded charge mass")
                if charge<=0:raise ValueError("Actual loaded charge mass must be positive")
            elif charge_basis is not None:raise ValueError("A measured charge basis needs a measured charge mass")
            # Round-trip validation also detaches all data from mutable UI values.
            frozen=plan_from_document(plan.to_dict()).to_dict()
            settings=dict(trial_name=validate_trial_name(name),plan=frozen,geometry=deepcopy(GEOMETRY),
                          actual_loaded_charge_g=str(loaded_charge_g).strip() if loaded_charge_g is not None else None,
                          loaded_charge_basis=charge_basis,
                          charge_record_source="operator-entered measurement" if loaded_charge_g is not None else "slider plan; actual mass not independently recorded",
                          planned_host_equivalent_charge_g=plan.charge_mass_g,target_crystal_mass_g=plan.target_mass_g,
                          translation_limits_mm=validate_limits(limits),operator=bounded_text(operator,"Operator",120),
                          notes=bounded_text(notes,"Notes"),device_settings=deepcopy(device_settings or {}),
                          growth_sampling=self.backend.growth_sampling.record(),
                          software_version=version("cz-control"),simulation=self.backend.simulation,
                          control_mode="recording-only; no physical controller implemented")
            # Enforce JSON serialisability/size before taking any action.
            settings=json.loads(canonical(settings))
            snapshot=fresh_snapshot(self.backend)
            state=dict(settings=settings,status="recording",original_baseline=snapshot,
                       reference=dict(recipe_height_mm=0.,physical_height_mm=0.,snapshot=snapshot),
                       stop_anchor=None,calibration_count=0)
            state["prediction"]=recalibration_preview(state,0.,snapshot,limits)
            return self._write("trial_started",state,trial_id=uuid4().hex,reason="Operator confirmed contact; recording only")

    def mark_stopped(self):
        with self._lock:
            if self.backend.regulation_active:raise ValueError("Automatic regulation is still active; stop it first")
            current=self._require_current()
            if current["state"]["status"]=="ended":raise ValueError("This trial is already ended")
            state=deepcopy(current["state"]);state["stop_anchor"]=fresh_snapshot(self.backend)
            state["status"]="review_stopped"
            return self._write("trial_review_stopped",state,current,
                               reason="Operator reports regulation stopped; measurement recording continues")

    def end(self):
        with self._lock:
            current=self._require_current()
            if current["state"]["status"]=="ended":raise ValueError("This trial is already ended")
            state=deepcopy(current["state"]);state["status"]="ended"
            return self._write("trial_ended",state,current,reason="Named trial ended; session acquisition continues")

    def _require_current(self):
        if self._current is None:raise ValueError("Start or review a named trial first")
        return self._current

    def recalibrate(self,review,height_mm,*,limits,reason,attached=False,regulation_stopped=False,references_unchanged=False,
                    reconstruction=None,incident=None,mass_model_anchor=None,follow_mass_model=False):
        """Commit a new reference; no controller starts or motor movement occur."""
        with self._lock:
            if not attached or not regulation_stopped:raise ValueError("Confirm retained contact and stopped regulation")
            if self.backend.regulation_active:raise ValueError("Stop automatic regulation before calibrating")
            if not references_unchanged:raise ValueError("Confirm that balance tare and motor zero are unchanged")
            if not bounded_text(reason,"Calibration reason"):raise ValueError("Enter a calibration reason")
            # Reload external evidence at apply, so a stale/modified review cannot
            # silently replace a later segment. Files are never opened writable.
            path=Path(review["path"]).resolve()
            records=read_trial_records(path)
            original=next((r for r in records if r["trial_id"]==review["trial_id"]),None)
            if original is None or original["hash"]!=review["hash"]:raise ValueError("The reviewed trial changed; reload it")
            validate_linked_history(original)
            if original["health"].get("fault") or original["health"].get("rejected",0):
                raise ValueError("Source recording is incomplete; resolve data integrity before recalibration")
            current=self._current
            if current and current["state"]["status"]!="ended" and current["hash"]!=review["hash"]:
                raise ValueError("A different or newer trial segment is active; review it first")
            if current and current["trial_id"]==review["trial_id"] and current["hash"]!=review["hash"]:
                raise ValueError("A newer trial reference exists; reload the current segment")
            state=deepcopy(original["state"])
            if state["settings"]["simulation"]!=self.backend.simulation:raise ValueError("Demo and physical trial records cannot be mixed")
            if state["settings"]["geometry"] not in (GEOMETRY, LEGACY_GEOMETRY):raise ValueError("Unsupported trial geometry model")
            alignment=None
            if reconstruction is not None:
                from .profile_alignment import INCIDENTS, alignment_at, verify_reconstruction
                if incident not in INCIDENTS:raise ValueError("Select a reviewed, recoverable interruption category")
                verify_reconstruction(reconstruction)
            snapshot=fresh_snapshot(self.backend)  # deliberately taken at Apply, not when the dialog opened
            model_record=None
            if follow_mass_model and mass_model_anchor is None:raise ValueError("A live mass-model anchor is required")
            if mass_model_anchor is not None:
                from .calibration_live import equivalent_height
                anchor=deepcopy(mass_model_anchor)
                if (anchor["review_hash"]!=review["hash"] or anchor["recording_id"]!=self.backend.session_id
                        or anchor["reference_epochs"]!=snapshot["reference_epochs"]):
                    raise ValueError("Mass-model reference changed; reselect the height with fresh monitoring")
                anchor_height=finite_number(anchor["height_mm"],"mass-model anchor height")
                anchor_mass=finite_number(anchor["mass_g"],"mass-model anchor mass")
                plan=plan_from_document(state["settings"]["plan"])
                if not 0<=anchor_height<sum(s.length_mm for s in plan.stages):raise ValueError("Invalid mass-model anchor height")
                model_height,clipped=equivalent_height(plan,anchor_height,float(snapshot["mass_g"])-anchor_mass)
                if follow_mass_model:
                    if clipped:raise ValueError("Mass-equivalent progress is outside the planned range; review manually")
                    height_mm=model_height
                model_record=dict(anchor=anchor,followed=bool(follow_mass_model),height_at_apply_mm=model_height,
                    clipped=clipped,interpretation="Mass-equivalent recipe progress, not measured axial height")
            if reconstruction is not None:
                alignment=alignment_at(plan_from_document(state["settings"]["plan"]),reconstruction,height_mm)
                alignment["incident"]=incident
                if model_record is not None:alignment["mass_model"]=model_record
            if alignment is not None and abs(float(snapshot["motor_position_mm"])-alignment["tip_position_mm"])>.005:
                raise ValueError("Translation moved since shape review; reconstruct and align the profile again")
            if not self.backend.simulation:
                old=state["original_baseline"]["translation_safety"]["configuration"]
                new=snapshot["translation_safety"]["configuration"]
                if any(old[key]!=new[key] for key in ("part","serial","resolution","encoder")):
                    raise ValueError("Motor identity or position scaling changed; do not reuse this trial reference")
            prediction=recalibration_preview(state,height_mm,snapshot,limits)
            state["reference"]=dict(recipe_height_mm=prediction["recipe_height_mm"],
                                    physical_height_mm=prediction["physical_height_mm"],snapshot=snapshot)
            state["prediction"]=prediction;state["calibration_count"]+=1;state["status"]="review_stopped"
            state["control_restart_required"]=True
            state["estimation_window_start"]=snapshot["readings"]["balance"]
            if alignment is not None:state["shape_alignment"]=alignment
            else:state.pop("shape_alignment",None)
            # Keep the pause delta in this event; next segment starts from this mass.
            state["stop_anchor"]=snapshot
            source=None
            if path!=self.backend.recorder.path.resolve():
                source={key:original[key] for key in ("trial_id","hash","revision","sequence","path")}
                source["clean_shutdown"]=original["clean_shutdown"]
                source["health"]=original["health"]
            return self._write("trial_calibrated",state,original,reason=reason,source=source)
