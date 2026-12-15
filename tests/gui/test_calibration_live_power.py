"""Monitoring never stops with regulation; manual power retains one owner."""

from dataclasses import replace
from decimal import Decimal
from queue import Queue
from types import SimpleNamespace
from pathlib import Path
import importlib.util
import plistlib
import struct

import pytest

from cz_control.gui.app import ControlDashboard
from cz_control.gui.calibration_live import anchor_for_height, equivalent_height, live_observations, mass_marker
from cz_control.gui.calibration_power import ramp_values
from cz_control.gui.runtime import DeviceEvent
from cz_control.gui.trial_dialog import TrialDialog
from cz_control.gui.trial_journal import fresh_snapshot
from test_trial_journal import backend, plan, readings as pdc_readings, start, LIMITS
from cz_control.devices.generator import RegulationMode


def readings(b, **kwargs):
    pdc_readings(b, **kwargs)
    event=b.latest("generator")
    b.put(replace(event,payload=replace(event.payload,selected_mode=RegulationMode.UDC,
        setpoint_percent=Decimal("20"),working_power_percent=Decimal("2.1"),
        calculated_power_percent=Decimal("2.09"),voltage_percent=Decimal("20"),
        current_percent=Decimal("10.45"),power_basis="U_percent*I_percent/100")))
from test_profile_alignment import trace


def power_dashboard(backend):
    calls=[];logs=[]
    worker=SimpleNamespace(submit=lambda label,action,**kwargs:calls.append((label,action,kwargs)))
    app=SimpleNamespace(events=backend,workers={"generator":worker},writable_devices={"generator"},
        controls_enabled=True,simulation=False,maximum_power_percent=Decimal(5),_closing=False,
        _switching_session=False,_growth_locked=False,_translation_interlock=False,_trial_dialog=None,
        _log=lambda message,**kwargs:logs.append(message),_confirm_physical=lambda message:True)
    app._calibration_power_gate=lambda hold=False:ControlDashboard._calibration_power_gate(app,hold)
    app._submit=lambda *a,**kw:ControlDashboard._submit(app,*a,**kw)
    return app,calls,logs


def test_calibration_ramp_and_hold_reuse_worker_and_record_intents(backend):
    readings(backend);app,calls,logs=power_dashboard(backend)
    worker=app.workers["generator"]
    assert ControlDashboard._calibration_power_ramp(app,"2.2",".5")
    assert app.workers["generator"] is worker and len(calls)==1
    applied=[]
    calls[0][1](SimpleNamespace(start_ramp=lambda target,slope:applied.append((target,slope))))
    assert applied==[(Decimal("2.2"),Decimal(".5"))]
    assert ControlDashboard._calibration_power_hold(app)
    assert calls[1][0]=="hold ramp" and calls[1][2]=={"always_run":True}
    calls[1][1](SimpleNamespace(cancel_ramp=lambda:applied.append("hold")))
    assert applied[-1]=="hold"
    assert len(backend.history("weight_g"))==1


@pytest.mark.parametrize("target,slope",[("NaN","1"),("6","1"),("-1","1"),("2","0"),("2","Infinity")])
def test_invalid_calibration_power_never_reaches_worker(backend,target,slope):
    readings(backend);app,calls,logs=power_dashboard(backend)
    assert not ControlDashboard._calibration_power_ramp(app,target,slope)
    assert calls==[]


def test_new_pid_ownership_blocks_confirmed_and_queued_ramps(backend):
    readings(backend);app,calls,logs=power_dashboard(backend)
    app._confirm_physical=lambda message:setattr(backend,"regulation_active",True) or True
    assert not ControlDashboard._calibration_power_ramp(app,2,1) and calls==[]
    backend.regulation_active=False;app._confirm_physical=lambda message:True
    assert ControlDashboard._calibration_power_ramp(app,2,1)
    backend.regulation_active=True
    with pytest.raises(ValueError,match="automatic regulation"):
        calls[0][1](SimpleNamespace(start_ramp=lambda *a:pytest.fail("must not apply")))


def test_stale_monitoring_blocks_new_ramp_but_does_not_block_hold(backend):
    readings(backend);app,calls,logs=power_dashboard(backend)
    backend.put(DeviceEvent.now("balance","state","disconnected"))
    assert not ControlDashboard._calibration_power_ramp(app,2,1)
    assert ControlDashboard._calibration_power_hold(app)
    assert [c[0] for c in calls]==["hold ramp"]


def test_monitoring_remains_live_while_generator_ramps_and_regulation_is_off(backend):
    readings(backend)
    generator=replace(backend.latest("generator").payload,ramp_active=True,ramp_target_percent=Decimal(3))
    backend.put(DeviceEvent.now("generator","reading",generator))
    backend.regulation_active=False
    live=live_observations(backend)
    assert live["monitoring"] and live["recording"] and not live["regulation_active"]
    assert live["generator"].ramp_active and live["mass_g"] is not None
    with pytest.raises(ValueError,match="hold its ramp"):fresh_snapshot(backend)
    backend.regulation_active=True
    assert live_observations(backend)["monitoring"]


def test_mass_model_moves_recipe_marker_without_moving_motor_or_rewriting_reference(backend,plan):
    review=start(backend,plan)
    live=live_observations(backend);anchor=anchor_for_height(review,5,live)
    readings(backend,mass="245.300000001")
    changed=live_observations(backend);marker=mass_marker(review,anchor,changed)
    assert marker["height_mm"]>5 and marker["delta_mass_g"]==pytest.approx(.3)
    assert changed["position_mm"]==live["position_mm"]==-200
    assert backend.trials.current["hash"]==review["hash"]
    assert "not measured" in marker["interpretation"]
    backend.put(DeviceEvent.now("balance","command_requested",{"label":"tare"}))
    assert mass_marker(review,anchor,live_observations(backend)) is None


def test_mass_follow_uses_apply_mass_even_if_it_changed_after_confirmation(trace):
    from cz_control.gui.profile_alignment import reconstruct_profile, INCIDENTS
    backend,plan,review,publish,width=trace
    shape=reconstruct_profile(review,fit_seconds=600)
    live=live_observations(backend);anchor=anchor_for_height(review,5,live)
    publish(3603,pulling=False,position=shape["tip_position_mm"],mass_extra=.25)
    expected,_=equivalent_height(plan,5,.25)
    result=backend.trials.recalibrate(review,5,limits=LIMITS,reason="Live mass adjustment",
        attached=True,regulation_stopped=True,references_unchanged=True,reconstruction=shape,incident=INCIDENTS[0],
        mass_model_anchor=anchor,follow_mass_model=True)
    assert result["state"]["reference"]["recipe_height_mm"]==pytest.approx(expected)
    assert result["state"]["reference"]["physical_height_mm"]==pytest.approx(shape["physical_tip_mm"])
    assert result["state"]["shape_alignment"]["mass_model"]["followed"] is True
    assert result["state"]["original_baseline"]==review["state"]["original_baseline"]


def test_monitoring_tick_runs_during_long_history_or_save_operation():
    calls=[]
    dialog=SimpleNamespace(_closed=False,_results=Queue(),_busy=True,_confirming=False,_shape_results=Queue(),
        _shape_busy=False,review=None,winfo_ismapped=lambda:True,_last_preview=-1e20,
        _live_tick=lambda:calls.append("live"),_preview=lambda:calls.append("preview"),after=lambda *a:calls.append("scheduled"))
    dialog._poll=lambda:None
    TrialDialog._poll(dialog)
    assert calls==["live","preview","scheduled"]


def test_launcher_icon_is_packaged_and_copied_without_external_runtime_dependency(tmp_path):
    project=Path(__file__).resolve().parents[2]
    spec=importlib.util.spec_from_file_location("icon_launcher",project/"tools"/"create_mac_launcher.py")
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    python=tmp_path/"python";python.touch()
    app=module.create_launcher(tmp_path/"CZ Control.app",python,project)
    info=plistlib.loads((app/"Contents"/"Info.plist").read_bytes())
    data=(app/"Contents"/"Resources"/info["CFBundleIconFile"]).read_bytes()
    assert data[:4]==b"icns" and struct.unpack(">I",data[4:8])[0]==len(data)
    assets=project/"src"/"cz_control"/"gui"/"assets"
    assert (assets/"cz-control-window.png").read_bytes().startswith(b"\x89PNG")
    assert (assets/"cz-control.ico").read_bytes()[:4]==b"\x00\x00\x01\x00"
