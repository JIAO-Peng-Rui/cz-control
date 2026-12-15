"""Reconstruct measured area, translate only height, and preserve provenance."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import math
import sqlite3
import time

import pytest

from cz_control.growth_profiles import build_growth_plan, load_growth_profiles
from cz_control.gui.backend import SessionBackend
from cz_control.gui.profile_alignment import alignment_at, reconstruct_profile, shifted_outline, verify_reconstruction
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent, TranslationSnapshot
from cz_control.gui.trial_dialog import CalibrationProfile, INCIDENTS, profile_bounds
from test_trial_journal import LIMITS, readings


@pytest.fixture
def trace(tmp_path):
    clock=[time.monotonic()+.2]
    backend=SessionBackend(tmp_path,simulation=False,monotonic=lambda:clock[0],commit_interval=.01);backend.start()
    plan=build_growth_plan(load_growth_profiles()[0]);readings(backend)
    initial=backend.trials.start(plan,name="Measured shape",limits=LIMITS,attached=True)
    origin=clock[0];utc=datetime.now(timezone.utc)
    translation=backend.latest("translation").payload;generator=backend.latest("generator").payload
    width=plan.stages[0].start_diameter_mm
    mass_per_mm=plan.density_g_cm3*math.pi*width**2/4000
    def publish(t,*,pulling=True,mass_extra=0.,position=None):
        clock[0]=origin+t
        p=-200+.7*t/3600 if position is None else position
        mass=245+mass_per_mm*(p+200)+mass_extra
        payloads=(("translation",replace(translation,position_mm=Decimal(str(p)),velocity_mm_per_min=Decimal(str(.7/60 if pulling else 0)))),
                  ("balance",BalanceSnapshot(Decimal(str(mass)),"g",True)),("generator",generator))
        for device,payload in payloads:
            backend.put(DeviceEvent(device,"reading",payload,utc+timedelta(seconds=t),clock[0]))
    for t in range(1,3602,10):publish(t)
    publish(3602,pulling=False,position=-200+.7*3601/3600)
    stopped=backend.trials.mark_stopped()
    yield backend,plan,stopped,publish,width
    backend.close()


def test_reconstruction_uses_all_valid_samples_and_preserves_measured_width(trace):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    assert shape["points"]
    assert len(shape["points"])<=512
    assert all(p["diameter_mm"]==pytest.approx(width,rel=1e-7) for p in shape["points"])
    assert all(p["count"]>=5 and p["rms_g"]<1e-6 for p in shape["points"])
    assert shape["physical_tip_mm"]==pytest.approx(.7*3601/3600)
    verify_reconstruction(shape)
    original=deepcopy(shape["points"])
    shifted=shifted_outline(original,12.5)
    assert shape["points"]==original
    for a,b in zip(original,shifted):
        assert b["diameter_mm"]==a["diameter_mm"]
        assert b["recipe_height_mm"]==pytest.approx(a["height_mm"]+12.5)
    match=alignment_at(plan,shape,5)
    assert match["offset_mm"]==pytest.approx(5-shape["physical_tip_mm"])
    assert match["width_difference_mm"]==pytest.approx(0,abs=1e-6)
    assert match["ambiguous_constant_width"] is True


def test_alignment_commit_keeps_plan_and_baseline_and_uses_latest_paused_mass(trace):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    tip=shape["tip_position_mm"]
    publish(3603,pulling=False,position=tip,mass_extra=.25)
    saved=backend.trials.recalibrate(review,5,limits=LIMITS,reason="UI froze; contact remained",
        attached=True,regulation_stopped=True,references_unchanged=True,reconstruction=shape,incident=INCIDENTS[0])
    state=saved["state"]
    assert saved["settings_hash"]==review["settings_hash"]
    assert state["settings"]["plan"]==review["state"]["settings"]["plan"]
    assert state["original_baseline"]==review["state"]["original_baseline"]
    assert float(state["prediction"]["mass_change_since_stop_g"])==pytest.approx(.25)
    assert state["shape_alignment"]["reconstruction_hash"]==shape["hash"]
    assert state["shape_alignment"]["incident"]==INCIDENTS[0]
    assert state["shape_alignment"]["offset_mm"]==pytest.approx(5-shape["physical_tip_mm"])
    assert state["reference"]["physical_height_mm"]==pytest.approx(shape["physical_tip_mm"])
    assert state["control_restart_required"] and state["status"]=="review_stopped"
    assert "points" not in state["shape_alignment"] # raw trace stays on disk, not duplicated per journal event


def test_motion_after_review_requires_reconstructing_again(trace):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    publish(3604,pulling=False,position=shape["tip_position_mm"]+.02)
    with pytest.raises(ValueError,match="moved since shape review"):
        backend.trials.recalibrate(review,5,limits=LIMITS,reason="review",attached=True,regulation_stopped=True,
                                  references_unchanged=True,reconstruction=shape,incident=INCIDENTS[0])
    assert backend.trials.current["hash"]==review["hash"]


def test_modified_source_observation_blocks_alignment_even_if_not_an_anchor(trace):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    seq=shape["points"][0]["first_sequence"]
    with sqlite3.connect(backend.recorder.path) as db:
        raw=db.execute("SELECT payload_json FROM events WHERE sequence=?",(seq,)).fetchone()[0]
        data=json.loads(raw);data["value"]="12345"
        db.execute("UPDATE events SET payload_json=? WHERE sequence=?",(json.dumps(data),seq))
    with pytest.raises(ValueError,match="source measurements changed"):verify_reconstruction(shape)
    assert backend.trials.current["hash"]==review["hash"]


def test_mass_change_while_stationary_never_creates_additional_height_or_width(trace):
    backend,plan,review,publish,width=trace
    before=reconstruct_profile(review,fit_seconds=600)
    tip=before["tip_position_mm"]
    for t in range(3610,4201,10):publish(t,pulling=False,position=tip,mass_extra=(t-3610)*.01)
    reviewed=backend.trials.mark_stopped() # commit every pause measurement
    after=reconstruct_profile(reviewed,fit_seconds=600)
    assert after["points"]==before["points"]
    assert after["physical_tip_mm"]==before["physical_tip_mm"]
    assert after["rejected_sections"]["unpaired_unstable_or_not_pulling"]>before["rejected_sections"]["unpaired_unstable_or_not_pulling"]


def test_spatial_memory_bound_and_viewport_do_not_change_during_drag(trace):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=60,max_points=16)
    assert len(shape["points"])<=16
    bounds=profile_bounds(plan,shape)
    assert bounds[0]<0 and bounds[1]==sum(s.length_mm for s in plan.stages)
    from types import SimpleNamespace
    values=[]
    canvas=SimpleNamespace(plan=plan,reconstruction=shape,variable=SimpleNamespace(set=values.append),winfo_height=lambda:500)
    CalibrationProfile._choose(canvas,SimpleNamespace(y=230))
    CalibrationProfile._choose(canvas,SimpleNamespace(y=250))
    assert float(values[1])>float(values[0])
    assert profile_bounds(plan,shape)==bounds


def test_no_data_is_not_replaced_with_planned_or_synthetic_shape(trace):
    backend,plan,review,publish,width=trace
    with pytest.raises(ValueError,match="No reliable mass-derived shape"):
        alignment_at(plan,{"points":()},5)
    shape=reconstruct_profile(review,fit_seconds=600)
    changed=deepcopy(shape);changed["points"][0]["diameter_mm"]*=2
    with pytest.raises(ValueError,match="Shape review changed"):verify_reconstruction(changed)


@pytest.mark.parametrize("kind",["tare","reverse","generator_fault"])
def test_known_severe_history_requires_fresh_attempt(trace,kind):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    tip=shape["tip_position_mm"]
    publish(3603,pulling=False,position=tip)
    if kind=="tare":
        backend.put(DeviceEvent("balance","command_requested",{"label":"tare"},
                    datetime.now(timezone.utc)+timedelta(seconds=4000),backend._clock()))
    elif kind=="reverse":publish(3604,pulling=False,position=tip-.1)
    else:
        snapshot=backend.latest("generator").payload
        backend.put(DeviceEvent("generator","reading",replace(snapshot,fault_count=1),
                    datetime.now(timezone.utc)+timedelta(seconds=4000),backend._clock()))
    # End provides a durable barrier without manufacturing fresh valid readings.
    record=backend.trials.end()
    unsafe=reconstruct_profile(record,fit_seconds=600)
    assert unsafe["unsafe_history"]
    with pytest.raises(ValueError,match="fresh attempt"):alignment_at(plan,unsafe,5)


def test_missing_samples_split_profile_instead_of_fitting_across_gap(trace):
    backend,plan,review,publish,width=trace
    publish(4201) # ten-minute gap
    for t in range(4211,5402,10):publish(t)
    publish(5403,pulling=False,position=-200+.7*5401/3600)
    record=backend.trials.mark_stopped()
    shape=reconstruct_profile(record,fit_seconds=600)
    assert len({p["epoch"] for p in shape["points"]})>=2
    assert all(p["diameter_mm"]==pytest.approx(width,rel=1e-7) for p in shape["points"])


def test_overlay_leaves_reference_dashes_on_top_and_only_moves_estimate(trace):
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    from types import SimpleNamespace
    records=[]
    def create(kind):
        return lambda *args,**kwargs:records.append((kind,args,kwargs))
    canvas=SimpleNamespace(plan=plan,reconstruction=shape,variable=SimpleNamespace(get=lambda:"5"),
        actual_height=shape["physical_tip_mm"],delete=lambda _:None,winfo_width=lambda:320,winfo_height=lambda:600,
        create_polygon=create("polygon"),create_line=create("line"),create_oval=create("oval"),create_text=create("text"))
    CalibrationProfile.redraw(canvas)
    estimates=[i for i,r in enumerate(records) if r[0]=="oval"]
    dashes=[i for i,r in enumerate(records) if r[0]=="line" and "dash" in r[2]]
    assert estimates and dashes and min(dashes)>max(estimates)
