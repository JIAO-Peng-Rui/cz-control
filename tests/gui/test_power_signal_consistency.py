"""Power, nominal voltage and PDC stay distinct in views and durable references."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import OperatingState, RegulationMode
from cz_control.gui import app as app_module
from cz_control.gui.app import ControlDashboard
from cz_control.gui.backend import SessionBackend, read_recording_summary, trend_values
from cz_control.gui.recording_view import power_labels
from cz_control.gui.runtime import DeviceEvent, GeneratorSnapshot
from cz_control.gui.theme import AMBER, GREEN
from cz_control.gui.trial_journal import fresh_snapshot, read_trial_records
from test_trial_journal import backend, plan, readings, LIMITS


def generator():
    now=datetime.now(timezone.utc)
    return GeneratorSnapshot(RegulationMode.UDC,OperatingState.ON,D(37),D("12.5"),
        "RS232",True,True,True,0,0,False,D(11),working_power_percent=D("10.2"),
        calculated_power_percent=D(10),voltage_percent=D(40),current_percent=D(25),
        voltage_acquired_at=now,current_acquired_at=now,pdc_acquired_at=now,nominal_acquired_at=now,
        power_basis="U_percent*I_percent/100")


def test_udc_signals_never_substitute_nominal_voltage_or_pdc_for_power():
    sample=generator()
    values=trend_values(DeviceEvent.now("generator","reading",sample))
    assert values["power_actual"]==10
    assert values["power_setpoint"]==10.2
    assert values["power_target"]==11
    assert values["generator_udc_setpoint"]==37
    assert values["generator_pdc"]==12.5
    missing=replace(sample,calculated_power_percent=None,working_power_percent=None,ramp_target_percent=None)
    unavailable=trend_values(DeviceEvent.now("generator","reading",missing))
    assert not {"power_actual","power_setpoint","power_target"}&unavailable.keys()
    assert unavailable["generator_udc_setpoint"]==37


def test_pdc_compatibility_and_held_target_use_correct_power_scale():
    sample=replace(generator(),selected_mode=RegulationMode.PDC,
        working_power_percent=None,calculated_power_percent=None,ramp_target_percent=None,power_basis="PDC")
    assert sample.actual_control_power_percent==D("12.5")
    assert sample.working_control_power_percent==sample.target_power_percent==37
    held=replace(generator(),ramp_target_percent=None)
    assert held.target_power_percent==D("10.2")


def test_monitoring_before_switching_to_udc_keeps_the_explicit_indicator_basis():
    # Connecting does not change generator mode; the UDC runtime still publishes
    # U/I-derived power while monitoring an existing PDC output.
    sample=replace(generator(),selected_mode=RegulationMode.PDC)
    assert sample.actual_control_power_percent==10 and sample.working_control_power_percent==D("10.2")
    values=trend_values(DeviceEvent.now("generator","reading",sample))
    assert values["power_actual"]==10 and values["generator_pdc"]==12.5
    assert "generator_udc_setpoint" not in values
    incomplete=replace(sample,calculated_power_percent=None,working_power_percent=None,ramp_target_percent=None)
    assert incomplete.actual_control_power_percent is None and incomplete.working_control_power_percent is None


def test_calibration_saves_distinct_power_fields_without_rewriting_measurements(backend,plan):
    readings(backend)
    sample=generator()
    backend.put(DeviceEvent.now("generator","reading",sample))
    record=backend.trials.start(plan,name="UDC reference",limits=LIMITS,attached=True)
    snapshot=record["state"]["reference"]["snapshot"]
    assert snapshot["power_signal_schema"]==2 and snapshot["power_basis"]==sample.power_basis
    assert snapshot["actual_power_percent"]=="10"
    assert snapshot["working_power_percent"]==snapshot["working_setpoint_percent"]=="10.2"
    assert snapshot["target_power_percent"]=="11"
    assert snapshot["generator_pdc_percent"]=="12.5"
    assert snapshot["generator_nominal_percent"]=="37" and snapshot["generator_nominal_quantity"]=="voltage"
    saved=read_trial_records(backend.recorder.path)[0]
    assert saved["hash"]==record["hash"] and saved["state"]["reference"]["snapshot"]==snapshot
    with sqlite3.connect(backend.recorder.path) as db:
        raw=json.loads(db.execute("SELECT payload_json FROM events WHERE device='generator' AND kind='reading' ORDER BY sequence DESC LIMIT 1").fetchone()[0])
        definitions=json.loads(db.execute("SELECT value FROM metadata WHERE key='session'").fetchone()[0])["power_signals"]
    assert raw["setpoint_percent"]=="37" and raw["actual_power_percent"]=="12.5"
    assert raw["calculated_power_percent"]=="10"
    assert raw["voltage_acquired_at"]==sample.voltage_acquired_at.isoformat()
    assert definitions["schema"]==2
    assert power_labels(read_recording_summary(backend.recorder.path))==(("Actual power","Working power"),"")


def test_calibration_rejects_incomplete_udc_power_instead_of_using_voltage(backend):
    readings(backend)
    backend.put(DeviceEvent.now("generator","reading",replace(generator(),working_power_percent=None)))
    with pytest.raises(ValueError,match="voltage cannot substitute for power"):
        fresh_snapshot(backend)


def test_load_advisory_does_not_inhibit_a_valid_reference_capture(backend):
    readings(backend)
    backend.put(DeviceEvent.now("generator","reading",replace(generator(),load_warning="Load changed -45%")))
    assert fresh_snapshot(backend)["actual_power_percent"]=="10"
    assert not backend.fault


@pytest.mark.parametrize("initial",[0,2,100])
def test_demo_power_projection_matches_ui_trends_and_electrical_basis(tmp_path,plan,initial):
    clock=SimpleNamespace(now=0.)
    backend=SessionBackend(tmp_path,temporary=True,monotonic=lambda:clock.now);backend.start()
    try:
        run=backend.start_growth_demo(plan,clock=lambda:clock.now,power_percent=initial)
        original=replace(generator(),load_warning="physical warning must not leak into a demo",load_reference=D(".63"))
        for h in (.1,5,50):
            clock.now=h
            backend.put(DeviceEvent.now("generator","reading",original))
            projected=backend.latest("generator").payload
            actual,working,target=map(D,map(str,run.powers(h)))
            assert projected.actual_control_power_percent==actual
            assert projected.working_control_power_percent==working
            assert projected.target_power_percent==target
            assert abs(projected.voltage_percent*projected.current_percent/100-actual)<D("1e-23")
            assert abs(projected.setpoint_percent**2/100-working)<D("1e-23")
            assert backend.history("power_actual")[-1][1]==float(actual)
            assert backend.history("power_setpoint")[-1][1]==float(working)
            assert backend.history("power_target")[-1][1]==float(target)
            assert projected.power_basis.startswith("demo:") and not projected.load_warning
            assert projected.load_reference is None
        assert original.setpoint_percent==37 and original.load_warning
    finally:backend.close()


def test_older_recordings_keep_generic_labels_and_explicit_review_note():
    labels,note=power_labels({})
    assert labels==("Recorded actual","Recorded setpoint") and "review before reuse" in note
    assert power_labels({"session":{"power_signals":{"schema":2}}})==(("Actual power","Working power"),"")


def test_load_warning_ui_never_opens_dialog_or_sends_commands_and_logs_transitions_only(monkeypatch,backend):
    def forbidden(*args,**kwargs):pytest.fail("An advisory must not interrupt or send a command")
    for method in ("askyesno","showwarning","showerror","showinfo"):
        monkeypatch.setattr(app_module.messagebox,method,forbidden)
    logged=[];statuses=[]
    def variable():
        result=SimpleNamespace(value="")
        result.set=lambda value:setattr(result,"value",value)
        return result
    app=SimpleNamespace(events=backend,simulation=True,_latest={},started_at=time.monotonic(),
        _workspace_mode="growth",_redraw_process_chart=lambda:None,_submit=forbidden,
        _set_status=lambda *args:statuses.append(args),_log=lambda message,**kwargs:logged.append((message,kwargs)),
        connection_settings=SimpleNamespace(load_warning_percent=30),generator_safety_note=variable(),
        generator_target_metric=variable(),generator_setpoint_metric=variable(),generator_actual_metric=variable(),
        generator_detail=variable())
    app._display_reading=lambda device,snapshot:ControlDashboard._display_reading(app,device,snapshot)
    sample=replace(generator(),ramp_active=True,load_warning="Load changed -45%")
    for workspace in ("growth","materials","setup"):
        app._workspace_mode=workspace
        sample=replace(sample,load_warning=f"Load changed -{45+len(statuses)}%")
        ControlDashboard._handle_event(app,DeviceEvent.now("generator","reading",sample))
        assert statuses[-1]==("generator","LOAD WARNING",AMBER)
        assert app.generator_safety_note.value==sample.load_warning
    assert len(logged)==1 and logged[0][1].get("error",False) is False
    assert app.generator_setpoint_metric.value=="10.200 %"
    assert app.generator_actual_metric.value=="10.000 %" and app.generator_target_metric.value=="11.000 %"
    ControlDashboard._handle_event(app,DeviceEvent.now("generator","reading",replace(sample,load_warning="")))
    assert statuses[-1]==("generator","LIVE",GREEN)
    assert len(logged)==2 and logged[-1][0]=="Load warning cleared"
    assert sample.ramp_active and sample.operating_state is OperatingState.ON


def test_unavailable_udc_feedback_is_displayed_as_unavailable_not_pdc(backend):
    # Exercise the same presentation method with distinct raw nominal/PDC values.
    values={}
    app=SimpleNamespace(events=backend,started_at=time.monotonic(),_workspace_mode="growth",
        _redraw_process_chart=lambda:None,_set_status=lambda *args:None,
        generator_detail=SimpleNamespace(set=lambda value:None))
    for key in ("generator_target_metric","generator_setpoint_metric","generator_actual_metric"):
        setattr(app,key,SimpleNamespace(set=lambda value,key=key:values.update({key:value})))
    missing=replace(generator(),working_power_percent=None,calculated_power_percent=None,ramp_target_percent=None)
    ControlDashboard._display_reading(app,"generator",missing)
    assert set(values.values())=={"— %"}
