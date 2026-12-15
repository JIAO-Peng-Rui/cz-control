"""Use the normal worker path to exercise 51950 with no physical generator."""

from contextlib import closing
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import FaultSummary, OperatingState, RegulationMode, SimulatedTruHeatGenerator
from cz_control.gui.alignment_safety import AlignmentGuard
from cz_control.gui.backend import SessionBackend
from cz_control.gui.generator_controls import cooling_trip_message, generator_interlock_message, generator_summary
from cz_control.gui.recording_view import cooling_history
from cz_control.gui.runtime import DeviceEvent, DeviceWorker, GeneratorReviewRequired
from cz_control.gui.udc_runtime import UdcGeneratorRuntime


@pytest.fixture(autouse=True)
def supervised_reset_only(monkeypatch):
    """These tests cover the operator-reviewed path, with automatic recovery off.

    Automatic 51950 recovery is tested in test_cooling_auto_recovery.py.
    """
    monkeypatch.setattr("cz_control.gui.udc_runtime.AUTO_RECOVERY_FAULTS", frozenset())


class Plant(SimulatedTruHeatGenerator):
    fault = (0, 0, 0)
    stops = 0
    starts = 0

    def read_fault_summary(self):
        return FaultSummary.now(*self.fault)

    def enable_output(self, **kwargs):
        self.starts += 1
        super().enable_output(**kwargs)

    def disable_output(self):
        self.stops += 1
        super().disable_output()


def test_trip_persists_once_before_readback_failure_without_an_open_view(tmp_path, monkeypatch):
    g = Plant(regulation_mode=RegulationMode.UDC)
    clock = SimpleNamespace(now=0)
    runtime = UdcGeneratorRuntime(g, monotonic=lambda: clock.now)
    session = SessionBackend(tmp_path, temporary=False, monotonic=lambda: clock.now)
    worker = DeviceWorker("generator", runtime, lambda r: r.poll(), session, interval_seconds=1)
    session.start()
    try:
        runtime.enable_output()
        runtime.start_ramp(4, 3600)
        clock.now = 1
        previous = runtime.poll()
        worker._publish_reading(previous)
        before = list(g.commanded_raw_values)
        g.fault = (1, 519, 50)
        clock.now = 2
        with monkeypatch.context() as patch:
            def lost_read():
                assert g.operating_state is OperatingState.OFF
                raise TimeoutError("read timed out")
            patch.setattr(g, "read_actual_current_percent", lost_read)
            with pytest.raises(TimeoutError):
                runtime.poll()
        trip = session.device_state("generator")
        assert trip.kind == "cooling_trip"
        assert "working 1.000%" in cooling_trip_message(trip.payload)
        assert trip.payload["previous"] is previous
        assert AlignmentGuard().observe("generator", trip.kind, trip.payload) == "generator_fault"
        assert "51950" in generator_summary(session.latest("generator"), trip, 2, configured=True)[0]
        for i in range(3, 6):
            clock.now = i
            worker._publish_reading(runtime.poll())
        g.fault = (0, 0, 0)
        clock.now = 6
        cleared = runtime.poll()
        assert cleared.cooling_review_required and cleared.output_interlock
        assert cleared.operating_state is OperatingState.OFF and not cleared.ramp_active
        assert g.stops == g.starts == 1 and g.commanded_raw_values == before
        event = DeviceEvent.now("generator", "reading", cleared)
        assert "REVIEW 51950" in generator_summary(event, event, event.monotonic_s, configured=True)[0]
        with pytest.raises(GeneratorReviewRequired, match="No current fault reported.*Previous 51950"):
            runtime.start_ramp(4, 3600)
        runtime.disable_output()
        runtime.enable_output()
        assert not runtime.poll().cooling_review_required
        assert g.read_power_setpoint_percent().raw == 0
    finally:
        runtime.shutdown()
        session.close()
    assert not session.fault
    with closing(sqlite3.connect(session.recorder.path)) as db:
        rows = db.execute("SELECT payload_json FROM events WHERE kind='cooling_trip'").fetchall()
    assert len(rows) == 1
    saved = json.loads(rows[0][0])
    assert saved["previous"]["selected_mode"] == "UDC"
    assert saved["previous"]["setpoint_percent"] == str(previous.setpoint_percent)
    assert saved["target_percent"] == "4" and Decimal(saved["working_percent"]) == 1
    assert saved["ramping"] and saved["slope_percent_per_hour"] == "3600"
    history, description = cooling_history(session.recorder.path, 0, 10)
    assert len(history) == 1 and "Recorded events" in description
    assert history[0][0] == trip.received_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    assert history[0][1:] == ("1", "Ramping", f"{previous.setpoint_percent:.3f}",
                             f"{previous.calculated_power_percent:.3f}", "1.000", "4.000", "3600.000")


def test_monitor_only_observes_output_loss_without_writes_or_stale_replay():
    g = Plant(regulation_mode=RegulationMode.UDC, operating_state=OperatingState.ON)
    g.settings = SimpleNamespace(output_changes_enabled=False, writes_enabled=False)
    clock = SimpleNamespace(now=0)
    runtime = UdcGeneratorRuntime(g, monotonic=lambda: clock.now)
    trips = []
    runtime.on_cooling_trip = trips.append
    runtime.poll()
    clock.now = 10
    g.operating_state = OperatingState.OFF
    g.fault = (1, 519, 50)
    assert runtime.poll().cooling_review_required
    g.fault = (0, 0, 0)
    runtime.poll()
    g.fault = (2, 519, 50)
    runtime.poll()
    assert len(trips) == 2 and all(t.payload["previous"] is None for t in trips)
    assert "No recent" in cooling_trip_message(trips[0].payload)
    assert not g.stops and not g.starts and not g.commanded_raw_values


def test_fault_number_alone_does_not_identify_power_supply_flow():
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    runtime.on_cooling_trip = lambda event: pytest.fail("unrelated fault")
    g.fault = (1, 500, 50)
    reading = runtime.poll()
    assert reading.output_interlock and not reading.cooling_review_required


def test_enable_during_an_unresolved_cooling_fault_is_rejected_even_at_zero():
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    runtime.enable_output()
    g.fault = (1, 519, 50)
    assert runtime.poll().cooling_review_required
    with pytest.raises(ValueError, match="Cooling review"):
        runtime.enable_output()
    assert g.starts == 1 and g.operating_state is OperatingState.OFF


def test_start_ramp_distinguishes_live_cleared_and_replacement_faults():
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    runtime.enable_output()
    g.set_voltage_setpoint_percent(1)
    before = list(g.commanded_raw_values)
    g.fault = (1, 519, 50)
    with pytest.raises(ValueError, match="reports fault 51950"):
        runtime.start_ramp(1, 5)
    assert runtime.poll().cooling_trip_id == 1
    g.fault = (0, 0, 0)
    with pytest.raises(GeneratorReviewRequired, match="Output OFF"):
        runtime.start_ramp(1, 5)
    g.fault = (1, 514, 30)
    with pytest.raises(ValueError, match="reports fault 51430"):
        runtime.start_ramp(1, 5)
    g.fault = (0, 519, 50)
    with pytest.raises(ValueError, match="Conflicting.*fault count 0"):
        runtime.start_ramp(1, 5)
    assert runtime.poll().cooling_trip_id == 2
    assert g.commanded_raw_values == before and g.starts == g.stops == 1
    g.fault = (0, 0, 0)
    runtime.disable_output()
    assert "Enable output at zero" in generator_interlock_message(runtime.poll())
    runtime.enable_output()
    assert runtime.start_ramp(1, 5) == 1
    assert runtime.poll().ramp_active
    # Monitoring continues during the new ramp, with no automatic recovery.
    g.fault = (1, 519, 50)
    assert runtime.poll().cooling_trip_id == 3
    assert g.operating_state is OperatingState.OFF and g.starts == 2


def test_pending_review_records_blocked_command_and_keeps_fresh_device_state(tmp_path):
    from threading import Event
    from cz_control.gui.app import ControlDashboard

    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    backend = SessionBackend(tmp_path, temporary=False)
    worker = DeviceWorker("generator", runtime, lambda r: r.poll(), backend, interval_seconds=10)
    backend.start()
    try:
        g.fault = (1, 519, 50)
        runtime.poll()
        g.fault = (0, 0, 0)
        worker.start()
        done = Event()
        worker.submit("start ramp", lambda r: r.start_ramp(1, 1))
        worker.submit("barrier", lambda r: done.set())
        assert done.wait(2)
        state = backend.device_state("generator")
        assert state.kind == "reading" and state.payload.cooling_review_pending
        assert generator_summary(state, state, state.monotonic_s, configured=True)[2]
        assert not g.starts and not g.commanded_raw_values
        messages = []
        app = SimpleNamespace(_log=lambda msg, **kw: messages.append(msg), _refresh_generator_header=lambda: None)
        while (event := backend.get_nowait()).kind != "command_blocked":
            assert event.kind != "error"
        ControlDashboard._handle_event(app, event)
        assert "start ramp blocked" in messages[0] and "No current fault reported" in messages[0]
    finally:
        worker.stop()
        backend.close()
    with closing(sqlite3.connect(backend.recorder.path)) as db:
        rows = db.execute("SELECT kind, payload_json FROM events WHERE kind IN ('error','command_blocked')").fetchall()
    assert len(rows) == 1 and rows[0][0] == "command_blocked"
    assert json.loads(rows[0][1])["request_id"]


def test_new_trip_during_enable_confirmation_invalidates_review():
    from cz_control.gui.app import ControlDashboard

    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    backend = SessionBackend(simulation=True, temporary=True)
    def trip_and_clear():
        g.fault = (1, 519, 50)
        runtime.poll()
        g.fault = (0, 0, 0)
        backend.put(DeviceEvent.now("generator", "reading", runtime.poll()))
    commands, prompts = [], []
    app = SimpleNamespace(events=backend, _closing=False, _switching_session=False, _growth_locked=False,
        writable_devices={"generator"}, simulation=False, controls_enabled=True,
        _confirm_physical=lambda text: prompts.append(text) or True,
        _submit=lambda *a, **k: commands.append(a[2]))
    try:
        trip_and_clear()
        ControlDashboard._enable_generator_output(app)
        assert "Previous 51950" in prompts[-1]
        trip_and_clear()
        with pytest.raises(ValueError, match="New cooling fault"):
            commands[0](runtime)
        assert not g.starts
        ControlDashboard._enable_generator_output(app)
        commands[1](runtime)
        assert g.starts == 1 and not runtime.poll().cooling_review_required
    finally:
        runtime.shutdown()
        backend.close()


def test_generator_card_updates_after_panel_reset_and_logs_clearance_once():
    from cz_control.gui.app import ControlDashboard

    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    notes, logs, status = [], [], []
    field = SimpleNamespace(set=lambda value: None)
    app = SimpleNamespace(started_at=0, events=SessionBackend(simulation=True, temporary=True),
        generator_actual_metric=field, generator_target_metric=field, generator_setpoint_metric=field,
        generator_detail=field, generator_safety_note=SimpleNamespace(set=notes.append),
        _redraw_process_chart=lambda: None, _set_status=lambda dev, text, color: status.append(text),
        _log=lambda msg, **kw: logs.append(msg))
    try:
        for g.fault in [(1, 519, 50), (0, 0, 0), (0, 0, 0)]:
            ControlDashboard._display_reading(app, "generator", runtime.poll())
        assert status == ["FAULT 51950", "REVIEW REQUIRED", "REVIEW REQUIRED"]
        assert "reports fault 51950" in notes[0]
        assert "Previous 51950" in notes[1] and "Enable output at zero" in notes[1]
        assert sum("No current fault reported" in line for line in logs) == 1
    finally:
        runtime.shutdown()
        app.events.close()


@pytest.mark.parametrize("decision", ["cancel", "confirm", "other fault", "new trip", "stale", "new session"])
def test_supervised_reset_from_tools_dialog(monkeypatch, decision):
    from dataclasses import replace
    from cz_control.gui import app as gui

    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    backend = SessionBackend(simulation=True, temporary=True)
    app = SimpleNamespace(events=backend, workers={"generator": object()}, writable_devices={"generator"},
                          _closing=False, _switching_session=False, _translation_interlock=False,
                          _growth_locked=False, simulation=False, controls_enabled=True)
    actions, prompts, notices, samples = [], [], [], []
    app._submit = lambda device, label, action, **kw: actions.append(action)
    runtime.on_command_sample = samples.append

    def publish(fault):
        g.fault = fault
        event = DeviceEvent.now("generator", "reading", runtime.poll())
        backend.put(event)
        return event

    def confirm(title, text, **kwargs):
        assert kwargs["default"] == "no" and "ALL pending faults" in text
        prompts.append(title)
        if decision == "other fault":
            publish((2, 519, 50))
            publish((1, 519, 50))
        if decision == "new trip":
            publish((0, 0, 0))
            publish((1, 519, 50))
        if decision == "new session":
            app.workers = {"generator": object()}
        return decision != "cancel"

    monkeypatch.setattr(gui.messagebox, "askyesno", confirm)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda title, text, **kw: notices.append(text))
    try:
        event = publish((1, 519, 50))
        if decision == "stale":
            backend.put(replace(event, monotonic_s=event.monotonic_s - 10))
        gui.ControlDashboard._review_cooling_fault(app)
        assert len(actions) == int(decision == "confirm")
        assert len(prompts) == int(decision != "stale")
        assert bool(notices) == (decision not in {"cancel", "confirm"})
        if actions:
            assert "Fault clearance confirmed" in actions[0](runtime)
            assert len(samples) == 1 and samples[0].cooling_review_pending
            assert samples[0].operating_state is OperatingState.OFF
            assert not samples[0].ramp_active and samples[0].setpoint_percent == 0
        assert not g.starts and not g.commanded_raw_values
    finally:
        backend.close()


@pytest.mark.parametrize("result", ["lost ack", "still active", "replacement"])
def test_uncertain_or_persistent_reset_cannot_repeat_for_same_trip(monkeypatch, result):
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    g.fault = (1, 519, 50)
    seen = runtime.poll()
    attempts = []

    def send(*, before_write):
        before_write()
        attempts.append(1)
        if result == "lost ack":
            raise TimeoutError("serial timeout")
        if result == "replacement":
            g.fault = (1, 514, 31)

    monkeypatch.setattr(g, "reset_cooling_fault", send)
    for _ in range(2):
        with pytest.raises((GeneratorReviewRequired, RuntimeError)):
            runtime.reset_reviewed_cooling_fault(seen.cooling_trip_id, seen.cooling_reset_review_id,
                                                 check_confirmation=lambda: None)
    assert len(attempts) == 1
    assert not g.starts and not g.commanded_raw_values and runtime.output_interlock


def test_changed_ownership_at_wire_and_lost_feedback_invalidate_reset(monkeypatch):
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    g.fault = (1, 519, 50)
    seen = runtime.poll()
    reviews = []

    def confirm():
        if reviews:
            raise GeneratorReviewRequired("session changed")
        reviews.append(1)

    with pytest.raises(GeneratorReviewRequired, match="session changed"):
        runtime.reset_reviewed_cooling_fault(seen.cooling_trip_id, seen.cooling_reset_review_id,
                                             check_confirmation=confirm)
    assert g.fault == (1, 519, 50)
    with monkeypatch.context() as patch:
        def disconnected():
            raise TimeoutError("lost connection")
        patch.setattr(g, "read_fault_summary", disconnected)
        with pytest.raises(TimeoutError):
            runtime.poll()
    later = runtime.poll()
    assert later.cooling_trip_id == seen.cooling_trip_id
    assert later.cooling_reset_review_id != seen.cooling_reset_review_id
    with pytest.raises(GeneratorReviewRequired):
        runtime.reset_reviewed_cooling_fault(seen.cooling_trip_id, seen.cooling_reset_review_id,
                                             check_confirmation=lambda: None)
    assert g.fault == (1, 519, 50) and not g.starts


def test_reviewed_reset_through_worker_records_confirmation_and_clearance(tmp_path, monkeypatch):
    from threading import Event
    from cz_control.gui import app as gui

    backend = SessionBackend(tmp_path, temporary=False)
    g = Plant(regulation_mode=RegulationMode.UDC)
    g.fault = (1, 519, 50)
    runtime = UdcGeneratorRuntime(g)
    worker = DeviceWorker("generator", runtime, lambda device: device.poll(), backend, interval_seconds=0.1)
    app = SimpleNamespace(events=backend, workers={"generator": worker}, writable_devices={"generator"},
                          _closing=False, _switching_session=False, _translation_interlock=False,
                          _growth_locked=False, simulation=False, controls_enabled=True)
    app._submit = lambda *args, **kw: gui.ControlDashboard._submit(app, *args, **kw)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *args, **kw: True)
    backend.start()
    try:
        worker.start()
        observed = Event()
        # Publish one complete acquisition before opening the operator dialog.
        def acquire(device):
            worker._publish_reading(device.poll())
            observed.set()
        worker.submit("acquire", acquire)
        assert observed.wait(2)
        gui.ControlDashboard._review_cooling_fault(app)
        finished = Event()
        worker.submit("barrier", lambda device: finished.set())
        assert finished.wait(2)
        cleared = backend.latest("generator").payload
        assert cleared.cooling_review_pending and not cleared.ramp_active
        assert cleared.operating_state is OperatingState.OFF and cleared.setpoint_percent == 0
        assert not g.starts and not g.commanded_raw_values
    finally:
        worker.stop()
        backend.close()
    with closing(sqlite3.connect(backend.recorder.path)) as db:
        records = [(kind, json.loads(payload)) for kind, payload in db.execute(
            "SELECT kind,payload_json FROM events WHERE device='generator' AND "
            "kind IN ('command_intent','command_requested','command') ORDER BY rowid")]
    reset_records = [(kind, data) for kind, data in records if data["label"] == "reset reviewed cooling fault"]
    assert [kind for kind, _ in reset_records] == ["command_intent", "command_requested", "command"]
    assert reset_records[0][1]["parameters"] == {"reviewed_cooling_trip": 1, "operator_confirmed_cooling": True}
    assert reset_records[1][1]["request_id"] == reset_records[2][1]["request_id"]
    assert "clearance confirmed" in reset_records[2][1]["result"]
