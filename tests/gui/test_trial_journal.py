"""Durable references, stopped-period telemetry and read-only cross-session review."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from threading import Event, Thread
import time
from zipfile import ZipFile

import pytest

from cz_control.devices.generator import OperatingState, RegulationMode
from cz_control.devices.translation.limit_safety import EXPECTED_INPUTS, LimitConfiguration, LimitStatus
from cz_control.growth_profiles import build_growth_plan, load_growth_profiles
from cz_control.gui.backend import Record, SessionBackend, SQLiteRecorder
from cz_control.gui.growth_demo import mass_at
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent, GeneratorSnapshot, TranslationSnapshot
from cz_control.gui.trial_journal import digest, fresh_snapshot, read_trial_records, recalibration_preview


LIMITS=(-300,20)


@pytest.fixture
def plan():return build_growth_plan(load_growth_profiles()[0])


@pytest.fixture
def backend(tmp_path):
    b=SessionBackend(tmp_path,simulation=False,commit_interval=.01);b.start()
    yield b
    b.close()


def readings(b,*,mass="245.000000001",position="-200",velocity="0",stable=True,stamp=None):
    generator=GeneratorSnapshot(RegulationMode.PDC,OperatingState.OFF,Decimal("2.1"),Decimal("2.09"),
                                "RS232",True,False,False,0,0,False,None)
    safety=LimitStatus(configuration=LimitConfiguration("LMDCE423","test-serial","LMDCM 5.017",EXPECTED_INPUTS,1,0,256,0),
                       configured=True,ready=True)
    for device,value in (("balance",BalanceSnapshot(Decimal(mass),"g",stable)),
                         ("translation",TranslationSnapshot(Decimal(position),Decimal(velocity),0,limit_status=safety)),
                         ("generator",generator)):
        b.put(DeviceEvent(device,"reading",value,datetime.now(timezone.utc),time.monotonic() if stamp is None else stamp))


def start(b,plan,**kwargs):
    readings(b)
    return b.trials.start(plan,name="CWO test",loaded_charge_g="400.0100",charge_basis="Raw precursor mixture",
                          limits=LIMITS,attached=True,**kwargs)


def test_trial_start_is_committed_with_frozen_settings_and_exact_baseline(backend,plan):
    record=start(backend,plan,operator="P",notes="Recipe verification")
    # Return implies durable visibility even with a second reader, not only queued acceptance.
    saved=read_trial_records(backend.recorder.path)[0]
    assert saved["hash"]==record["hash"]
    settings=saved["state"]["settings"]
    assert settings["actual_loaded_charge_g"]=="400.0100"
    assert settings["loaded_charge_basis"]=="Raw precursor mixture"
    assert settings["planned_host_equivalent_charge_g"]==plan.charge_mass_g
    assert settings["target_crystal_mass_g"]==plan.target_mass_g
    assert settings["plan"]["inputs"]["yield_fraction"]==.55
    assert settings["geometry"]["model"]=="circular-v1"
    assert saved["state"]["original_baseline"]["mass_g"]=="245.000000001"
    assert backend.recorder.status.committed==backend.recorder.status.accepted
    record["state"]["settings"]["trial_name"]="mutated UI"
    assert backend.trials.current["state"]["settings"]["trial_name"]=="CWO test"


def test_slider_plan_needs_no_reentry_or_invented_actual_charge(backend,plan):
    readings(backend)
    record=backend.trials.start(plan,name="Slider only",limits=LIMITS,attached=True)
    settings=record["state"]["settings"]
    assert settings["planned_host_equivalent_charge_g"]==plan.charge_mass_g
    assert settings["target_crystal_mass_g"]==plan.target_mass_g
    assert settings["actual_loaded_charge_g"] is None and settings["loaded_charge_basis"] is None
    assert "not independently recorded" in settings["charge_record_source"]
    assert read_trial_records(backend.recorder.path)[0]["hash"]==record["hash"]


def test_calibration_uses_apply_mass_preserves_pause_and_changes_only_reference(backend,plan):
    original=start(backend,plan)
    stopped=backend.trials.mark_stopped()
    readings(backend,mass="247.125000001",position="-198")
    saved=backend.trials.recalibrate(stopped,30,limits=LIMITS,reason="Shoulder differs from plan",
                                    attached=True,regulation_stopped=True,references_unchanged=True)
    state=saved["state"];pred=state["prediction"]
    assert saved["revision"]==3 and saved["previous_hash"]==stopped["hash"]
    assert state["original_baseline"]==original["state"]["original_baseline"]
    assert state["reference"]["snapshot"]["mass_g"]=="247.125000001"
    assert state["reference"]["physical_height_mm"]==2
    assert state["reference"]["recipe_height_mm"]==30
    assert pred["mass_change_since_stop_g"]=="2.125000000"
    assert pred["revised_final_grown_mass_g"]==pytest.approx(2.125+plan.target_mass_g-mass_at(plan,30/.7))
    assert state["status"]=="review_stopped"
    assert state["control_restart_required"] is True
    assert state["estimation_window_start"]==state["reference"]["snapshot"]["readings"]["balance"]
    assert all(datetime.fromisoformat(row["finishes_utc"])>datetime.fromisoformat(row["starts_utc"])
               for row in pred["stage_schedule"])
    assert saved["settings_hash"]==original["settings_hash"]
    with sqlite3.connect(backend.recorder.path) as db:
        masses=db.execute("SELECT value FROM trends WHERE channel='weight_g' ORDER BY sequence").fetchall()
        kinds=[r[0] for r in db.execute("SELECT kind FROM events ORDER BY sequence")]
    assert len(masses)==2 and masses[0][0]==pytest.approx(245)
    assert not any("command" in kind for kind in kinds)
    assert read_trial_records(backend.recorder.path)[0]["hash"]==saved["hash"]
    with pytest.raises(ValueError,match="changed|newer"):
        backend.trials.recalibrate(stopped,31,limits=LIMITS,reason="stale dialog",attached=True,regulation_stopped=True,references_unchanged=True)


def test_mass_change_without_pulling_does_not_become_height(backend,plan):
    initial=start(backend,plan);backend.trials.mark_stopped()
    readings(backend,mass="250.00")
    preview=recalibration_preview(initial["state"],10,fresh_snapshot(backend),LIMITS)
    assert preview["physical_height_mm"]==0
    assert preview["mass_change_since_stop_g"]=="4.999999999"


@pytest.mark.parametrize("change,error",[
    ({"stable":False},"stable"),({"velocity":"0.1"},"Stop translation"),
    ({"stamp":time.monotonic()-100},"stale")])
def test_bad_measurements_block_mutation(backend,plan,change,error):
    old=start(backend,plan);readings(backend,**change)
    with pytest.raises(ValueError,match=error):
        backend.trials.recalibrate(old,10,limits=LIMITS,reason="check",attached=True,regulation_stopped=True,references_unchanged=True)
    assert backend.trials.current["hash"]==old["hash"]


def test_disconnect_and_fault_reject_cached_reading(backend,plan):
    start(backend,plan)
    backend.put(DeviceEvent.now("balance","state","disconnected"))
    with pytest.raises(ValueError,match="disconnected"):fresh_snapshot(backend)


def test_travel_and_zero_reference_cannot_be_bypassed_by_recipe_marker(backend,plan):
    old=start(backend,plan)
    readings(backend,position="19")
    with pytest.raises(ValueError,match="travel"):
        backend.trials.recalibrate(old,100,limits=LIMITS,reason="check",attached=True,regulation_stopped=True,references_unchanged=True)
    readings(backend)
    with pytest.raises(ValueError,match="limits changed"):
        backend.trials.recalibrate(old,100,limits=(-299,21),reason="check",attached=True,regulation_stopped=True,references_unchanged=True)
    backend.put(DeviceEvent.now("balance","command_requested",{"label":"tare"}));readings(backend)
    with pytest.raises(ValueError,match="tare|motor-zero"):
        backend.trials.recalibrate(old,10,limits=LIMITS,reason="check",attached=True,regulation_stopped=True,references_unchanged=True)


def test_reference_command_requires_completion_and_post_command_reading(backend,plan):
    readings(backend)
    backend.put(DeviceEvent.now("balance","command_requested",{"label":"tare"}))
    readings(backend,mass="250")
    with pytest.raises(ValueError,match="operation to finish"):fresh_snapshot(backend)
    backend.put(DeviceEvent.now("balance","command",{"label":"tare","result":None}))
    with pytest.raises(ValueError,match="new readings"):fresh_snapshot(backend)
    readings(backend,mass="0")
    record=backend.trials.start(plan,name="After tare",limits=LIMITS,attached=True)
    assert record["state"]["original_baseline"]["mass_g"]=="0"


def test_changed_motor_and_unverified_hardware_limits_reject_calibration(backend,plan):
    record=start(backend,plan)
    event=backend.latest("translation");snapshot=event.payload
    bad=replace(snapshot,limit_status=replace(snapshot.limit_status,ready=False))
    backend.put(DeviceEvent.now("translation","reading",bad))
    with pytest.raises(ValueError,match="hardware limits"):fresh_snapshot(backend)
    other=replace(snapshot.limit_status.configuration,serial="another-motor")
    backend.put(DeviceEvent.now("translation","reading",replace(snapshot,limit_status=replace(snapshot.limit_status,configuration=other))))
    with pytest.raises(ValueError,match="Motor identity"):
        backend.trials.recalibrate(record,10,limits=LIMITS,reason="wrong device",attached=True,
                                  regulation_stopped=True,references_unchanged=True)
    assert backend.trials.current["hash"]==record["hash"]


def test_import_never_writes_source_and_links_original_baseline_across_sessions(tmp_path,plan):
    first=SessionBackend(tmp_path/"first",simulation=False);first.start();old=start(first,plan)
    first.trials.mark_stopped();first.close()
    source=first.recorder.path;before=source.read_bytes();review=read_trial_records(source)[0]
    second=SessionBackend(tmp_path/"second",simulation=False);second.start()
    try:
        assert second.trials.current is None # opening a log does not adopt or resume it
        readings(second,mass="251",position="-190")
        linked=second.trials.recalibrate(review,35,limits=LIMITS,reason="Retained contact after interruption",
                                         attached=True,regulation_stopped=True,references_unchanged=True)
        assert linked["source"]["path"]==str(source)
        assert linked["source"]["hash"]==review["hash"]
        assert linked["trial_id"]==old["trial_id"]
        assert linked["state"]["reference"]["physical_height_mm"]==10
        assert linked["state"]["original_baseline"]==old["state"]["original_baseline"]
        assert read_trial_records(second.recorder.path)[0]["hash"]==linked["hash"]
        assert source.read_bytes()==before
    finally:second.close()


@pytest.mark.parametrize("damage",["payload","measurement","chain"])
def test_modified_journal_or_anchor_is_rejected(tmp_path,plan,damage):
    b=SessionBackend(tmp_path,simulation=False);b.start();first=start(b,plan);b.trials.mark_stopped();b.close()
    with sqlite3.connect(b.recorder.path) as db:
        if damage=="measurement":db.execute("DELETE FROM events WHERE device='balance'")
        else:
            seq,raw=db.execute("SELECT sequence,payload_json FROM events WHERE kind='trial_review_stopped'").fetchone()
            payload=json.loads(raw)
            if damage=="payload":payload["state"]["reference"]["recipe_height_mm"]=99
            else:
                payload["previous_hash"]="invalid";payload.pop("hash");payload["hash"]=digest(payload)
            db.execute("UPDATE events SET payload_json=? WHERE sequence=?",(json.dumps(payload),seq))
    with pytest.raises(ValueError,match="checksum|measurement|chain"):read_trial_records(b.recorder.path)


def test_demo_physical_records_and_missing_contact_cannot_mix(tmp_path,plan):
    first=SessionBackend(tmp_path/"physical",simulation=False);first.start();record=start(first,plan);first.close()
    second=SessionBackend(tmp_path/"demo",simulation=True,temporary=True);second.start()
    try:
        readings(second)
        with pytest.raises(ValueError,match="cannot be mixed"):
            second.trials.recalibrate(record,10,limits=LIMITS,reason="check",attached=True,regulation_stopped=True,references_unchanged=True)
        with pytest.raises(ValueError,match="contact"):
            second.trials.start(plan,name="test",loaded_charge_g=400,charge_basis="Calcined charge",limits=LIMITS)
    finally:
        path=second.recorder.path;second.close()
    assert not path.exists()


def test_a_failed_commit_does_not_publish_a_trial_state(backend,plan,monkeypatch):
    readings(backend)
    def failed(*a,**kw):raise OSError("disk unavailable")
    monkeypatch.setattr(backend,"append_trial_event",failed)
    with pytest.raises(OSError,match="disk unavailable"):
        backend.trials.start(plan,name="test",loaded_charge_g=400,charge_basis="Calcined charge",limits=LIMITS,attached=True)
    assert backend.trials.current is None


def test_pending_commit_keeps_acquisition_live_and_trial_unpublished(tmp_path,plan):
    entered=Event();release=Event()
    class SlowRecorder(SQLiteRecorder):
        def _flush(self,connection,batch):
            if any(r.receipt is not None for r in batch):entered.set();release.wait(3)
            super()._flush(connection,batch)
    b=SessionBackend(tmp_path,simulation=False,recorder_factory=SlowRecorder);b.start();readings(b)
    results=[]
    def operation():results.append(b.trials.start(plan,name="slow",loaded_charge_g=400,charge_basis="Calcined charge",limits=LIMITS,attached=True))
    thread=Thread(target=operation);thread.start()
    try:
        assert entered.wait(2)
        assert b.trials.current is None
        # TrialJournal's mutation lock does not own acquisition or backend history.
        readings(b,mass="246")
        assert b.latest("balance").payload.value==246
        assert len(b.history("weight_g"))==2
        assert results==[]
    finally:release.set();thread.join(3);b.close()
    assert len(results)==1 and b.recorder.status.rejected==0


def test_end_trial_keeps_monitoring_and_retains_all_past_data(backend,plan):
    start(backend,plan);ended=backend.trials.end();readings(backend,mass="250")
    assert ended["state"]["status"]=="ended"
    assert backend.latest("balance").payload.value==250
    assert len(backend.history("weight_g"))==2


def test_export_is_consistent_portable_and_does_not_overwrite_source(backend,plan,tmp_path):
    from cz_control.gui.trial_export import export_trial
    record=start(backend,plan)
    path=tmp_path/"trial.zip"
    export_trial(record,path)
    with ZipFile(path) as archive:
        manifest=json.loads(archive.read("manifest.json"))
        assert manifest["trial"]["hash"]==record["hash"]
        assert "including preparation, pauses" in manifest["scope"]
        archive.extract("session-01.sqlite3",tmp_path/"unpacked")
        csv=archive.read("session-01-measurements.csv").decode()
        assert "weight_g" in csv and "power_actual" in csv and "utc" in csv
    # Renaming the backup must not disable anchor validation or break its identity.
    exported=read_trial_records(tmp_path/"unpacked"/"session-01.sqlite3")[0]
    assert exported["hash"]==record["hash"]
    with pytest.raises(FileExistsError):export_trial(record,path)
    with pytest.raises(ValueError,match="source"):export_trial(record,backend.recorder.path,overwrite=True)


def test_transaction_failure_rolls_back_and_never_reports_success(tmp_path,plan):
    class FailingRecorder(SQLiteRecorder):
        def _flush(self,connection,batch):
            if any(r.receipt is not None for r in batch):
                connection.execute("INSERT INTO events VALUES (999,'x',0,0,'growth','trial_started','{}')")
                raise OSError("simulated write failure")
            super()._flush(connection,batch)
    b=SessionBackend(tmp_path,simulation=False,recorder_factory=FailingRecorder);b.start();readings(b)
    try:
        with pytest.raises(RuntimeError,match="could not be committed"):
            b.trials.start(plan,name="fail",loaded_charge_g=400,charge_basis="Calcined charge",limits=LIMITS,attached=True)
        assert b.trials.current is None
    finally:b.close()
    with sqlite3.connect(b.recorder.path) as db:
        assert db.execute("SELECT COUNT(*) FROM events WHERE device='growth'").fetchone()[0]==0
        assert db.execute("SELECT value FROM metadata WHERE key='clean_shutdown'").fetchone()[0]=="false"


def test_named_trial_and_recording_survive_workspace_navigation(backend,plan):
    from test_workspace_continuity import dashboard
    from cz_control.gui.app import ControlDashboard
    app=dashboard();app.events=backend
    app._display_reading=lambda *a:None
    app._redraw_process_chart=lambda:None
    record=start(backend,plan);journal=backend.trials
    for index,mode in enumerate(("materials","growth","setup")*5):
        ControlDashboard._switch_workspace(app,mode)
        readings(backend,mass=str(246+index))
        assert backend.trials is journal and journal.current["hash"]==record["hash"]
    assert len(backend.history("weight_g"))==16


def test_calibration_marker_changes_only_recipe_coordinate(plan):
    from types import SimpleNamespace
    from cz_control.gui.trial_dialog import CalibrationProfile
    values=[]
    canvas=SimpleNamespace(plan=plan,variable=SimpleNamespace(set=values.append),winfo_height=lambda:435)
    CalibrationProfile._choose(canvas,SimpleNamespace(y=200))
    assert float(values[-1])==pytest.approx(sum(s.length_mm for s in plan.stages)/2,abs=.001)
    CalibrationProfile._choose(canvas,SimpleNamespace(y=-20))
    assert float(values[-1])==0


def test_equivalent_area_metadata_and_existing_journal_hashes(backend, plan, monkeypatch):
    from cz_control.gui import trial_journal
    assert trial_journal.GEOMETRY["metadata_version"] == 2
    assert trial_journal.GEOMETRY["legacy_width_interpretation"] == "circular/equivalent-area diameter"
    with monkeypatch.context() as legacy:
        legacy.setattr(trial_journal, "GEOMETRY", trial_journal.LEGACY_GEOMETRY)
        record = start(backend, plan)
    saved = read_trial_records(backend.recorder.path)[0]
    assert saved["hash"] == record["hash"]
    assert saved["state"]["settings"]["geometry"] == trial_journal.LEGACY_GEOMETRY
    assert backend.trials.mark_stopped()["state"]["settings"]["geometry"] == trial_journal.LEGACY_GEOMETRY


def test_old_latched_reference_remains_readable_but_cannot_be_reused(backend, plan, tmp_path):
    from cz_control.gui.trial_journal import validate_linked_history
    # Synthesize a pre-fix record in a separate test DB including the correct
    # reference and event checksums. The source recording remains untouched.
    start(backend, plan)
    path = tmp_path / "historical.sqlite"
    with sqlite3.connect(backend.recorder.path) as source, sqlite3.connect(path) as old:
        source.backup(old)
        sequence, raw = old.execute(
            "SELECT sequence,payload_json FROM events WHERE kind='trial_started'").fetchone()
        event = json.loads(raw)
        state = event["state"]
        generator_seq = state["original_baseline"]["readings"]["generator"]["sequence"]
        raw = old.execute("SELECT payload_json FROM events WHERE sequence=?", (generator_seq,)).fetchone()[0]
        generator = dict(json.loads(raw), output_interlock="interrupted")
        old.execute("UPDATE events SET payload_json=? WHERE sequence=?", (json.dumps(generator), generator_seq))
        for ref in (state["original_baseline"], state["reference"]["snapshot"]):
            ref["readings"]["generator"]["payload_hash"] = digest(generator)
        event.pop("hash")
        event["hash"] = digest(event)
        old.execute("UPDATE events SET payload_json=? WHERE sequence=?", (json.dumps(event), sequence))
    saved = read_trial_records(path)[0]
    assert saved["hash"] == event["hash"]
    with pytest.raises(ValueError, match="interlock"):
        validate_linked_history(saved)
