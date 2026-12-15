"""Offline regression checks for control ownership, trial integrity and UI continuity."""

from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import sqlite3
import time
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import OperatingState, RegulationMode, SimulatedTruHeatGenerator
from cz_control.devices.translation import SimulatedTranslationController
from cz_control.gui import app as app_module
from cz_control.gui.app import ControlDashboard
from cz_control.gui.apple_shell import AppleControlDashboard
from cz_control.gui.backend import SessionBackend
from cz_control.gui.calibration_live import live_observations
from cz_control.gui.profile_alignment import reconstruct_profile
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent, DeviceWorker, poll_translation
from cz_control.gui.step_insertion import StepPermit, TranslationRuntime
from cz_control.gui.trial_dialog import INCIDENTS
from cz_control.gui.trial_journal import fresh_snapshot
from cz_control.gui.udc_runtime import UdcGeneratorRuntime
from test_profile_alignment import trace  # pytest fixture for a synthetic growth record
from test_trial_journal import LIMITS, readings
from test_udc_runtime import plant
from test_workspace_continuity import Clock, dashboard


@contextmanager
def session(tmp_path, **options):
    # Even for tests of the stricter physical-record validation policy,
    # SessionBackend only receives synthetic events. No device builder is used.
    backend = SessionBackend(tmp_path, commit_interval=0.01, **options)
    backend.start()
    try:
        yield backend
    finally:
        backend.close()


def test_overdue_generator_cycle_must_not_increase_voltage():
    gen, clock, runtime = plant(maximum=5)
    runtime.start_ramp(5, 40)
    read = gen.read_fault_summary

    def delayed_reply():
        clock.now += 4
        return read()

    gen.read_fault_summary = delayed_reply
    clock.now = 1
    state = runtime.poll()
    assert not any(gen.commanded_raw_values) and state.output_interlock


def test_connecting_alone_does_not_take_over_running_pdc():
    gen = SimulatedTruHeatGenerator(regulation_mode=RegulationMode.PDC,
                                    operating_state=OperatingState.ON, initial_percent=2)
    runtime = UdcGeneratorRuntime(gen)
    first, second = runtime.poll(), runtime.poll()
    assert first.operating_state is second.operating_state is OperatingState.ON


def test_zero_retarget_cannot_advance_old_upward_ramp():
    gen, clock, runtime = plant(maximum=5)
    runtime.start_ramp(5, 40)
    clock.now = 1
    runtime.start_ramp(0, 40)
    assert not any(gen.commanded_raw_values)


def test_close_reports_unconfirmed_shutdown(tmp_path, monkeypatch):
    def fail(_):
        raise RuntimeError("OFF not confirmed")

    with session(tmp_path, simulation=True, temporary=False) as backend:
        worker = DeviceWorker("generator", object(), lambda _: None, backend,
                              interval_seconds=1, shutdown=fail)
        worker.start()
        worker.stop()
        assert not worker.running
    with closing(sqlite3.connect(backend.recorder.path)) as db:
        errors = db.execute("SELECT payload_json FROM events WHERE kind='error'").fetchall()
    assert any("OFF not confirmed" in row[0] for row in errors)
    assert not backend.recorder.status.fault
    notices, destroyed = [], []
    monkeypatch.setattr(app_module.messagebox, "showerror",
                        lambda *a, **kw: notices.append(a))
    shell = SimpleNamespace(events=backend, _shutdown_done=SimpleNamespace(is_set=lambda: True),
                            destroy=lambda: destroyed.append(True))
    ControlDashboard._await_shutdown(shell)
    assert notices and "OFF not confirmed" in str(notices)


@pytest.mark.parametrize("route", ["mailbox", "workspace"])
def test_older_idle_reading_does_not_cancel_new_step(tmp_path, route):
    app = dashboard(AppleControlDashboard)
    clock = Clock()
    with session(tmp_path, monotonic=clock) as backend:
        app.events = backend
        axis = TranslationRuntime(SimulatedTranslationController(monotonic=clock),
                                  D(-300), D(20), monotonic=clock)
        backend.put(DeviceEvent.now("translation", "reading", poll_translation(axis)))
        plan = axis.prepare_step_plan(D(-20), D(120))
        permit = app._step_permit = StepPermit(clock())
        app._step_start_pending = True
        app._last_step_phase = "starting"
        app.translation_mode = SimpleNamespace(get=lambda: "step")
        app.translation_hint = SimpleNamespace(set=lambda *x: None)
        app._log = lambda *x, **k: None
        app._refresh_control_gates = lambda: None
        app.started_at = time.monotonic()
        app.translation_metric = app.translation_detail = app._calibration_position = app.translation_hint
        app.translation_ruler = SimpleNamespace(set_reading=lambda *args: None)
        app.connection_settings = SimpleNamespace(minimum_position=D(-300), maximum_position=D(20))
        app._redraw_process_chart = lambda: None
        if route == "workspace":
            # The prior idle reading was already shown just before the start.
            # Only the cached copy survives. No new sample is due yet.
            backend.get_nowait()
        backend.put(DeviceEvent.now("translation", "command", {
            "label": "start step insertion", "result": axis.start_step(plan, permit)}))
        order = []
        app._handle_event(backend.get_nowait())
        order.append(("first delivery", app._last_step_phase, permit.cancelled.is_set()))
        if route == "workspace":
            app._switch_workspace("materials")
            app._switch_workspace("setup")
        else:
            app._handle_event(backend.get_nowait())
        order.append((route, app._last_step_phase, permit.cancelled.is_set()))
        axis.poll_feedback()
        assert order[0][1:] == order[1][1:]
        assert axis.active and not permit.cancelled.is_set()


def test_completion_cannot_overtake_tare_intent(tmp_path):
    with session(tmp_path) as backend:
        worker = DeviceWorker("balance", None, lambda _: None, backend, interval_seconds=1)
        worker._thread = SimpleNamespace(is_alive=lambda: True)

        def finish_before_queue_put_returns(command):
            label, action, request_id = command
            backend.put(DeviceEvent.now("balance", "command",
                                       {"label": label, "result": action(None), "request_id": request_id}))

        # Deterministic scheduling of the legal interleaving between queue
        # handoff and publication. No thread timing or sleep is required.
        worker._commands = SimpleNamespace(put_nowait=finish_before_queue_put_returns)
        worker.submit("tare", lambda _: None)
        backend.put(DeviceEvent.now("balance", "reading", BalanceSnapshot(D(".6"), "g", True)))
        assert backend.mass_rate_estimate().count == 1


def test_latched_generator_trip_prevents_reference_snapshot(tmp_path):
    with session(tmp_path, simulation=False) as backend:
        readings(backend)
        gen, clock, runtime = plant(maximum=5)
        gen.disable_output()  # synthetic unexpected OFF, no fault number
        state = runtime.poll()
        assert state.output_interlock and not state.fault_count and not state.fault_number
        backend.put(DeviceEvent.now("generator", "reading", state))
        with pytest.raises(ValueError):
            fresh_snapshot(backend)


def test_review_does_not_ignore_intervening_fault(trace):
    backend, plan, review, publish, width = trace
    shape = reconstruct_profile(review, fit_seconds=600)
    assert not shape["unsafe_history"]
    tip = shape["tip_position_mm"]
    publish(3603, pulling=False, position=tip)
    event = backend.latest("generator")
    backend.put(replace(event, payload=replace(event.payload, fault_count=1, fault_number=50)))
    publish(3604, pulling=False, position=tip)
    deadline = time.monotonic() + 3
    while backend.recorder.status.committed < backend.recorder.status.accepted:
        assert time.monotonic() < deadline, "test recorder did not catch up"
        time.sleep(0.01)
    new = reconstruct_profile(review, fit_seconds=600)
    assert new["unsafe_history"].get("generator_fault")
    with pytest.raises(ValueError):
        backend.trials.recalibrate(
            review, 5, limits=LIMITS, reason="Review probe", attached=True,
            regulation_stopped=True, references_unchanged=True, reconstruction=shape,
            incident=INCIDENTS[0])


def test_gradual_reversal_is_detected(trace):
    backend, plan, review, publish, width = trace
    event = backend.latest("translation")
    for j in range(1, 101):
        position = event.payload.position_mm - D(".001") * j
        backend.put(replace(event, received_at=event.received_at + timedelta(seconds=j),
                            monotonic_s=event.monotonic_s + j,
                            payload=replace(event.payload, position_mm=position,
                                            velocity_mm_per_min=D("-.06"))))
    reviewed = reconstruct_profile(backend.trials.end(), fit_seconds=600)
    assert reviewed["unsafe_history"].get("reverse_motion")


def test_calibration_slope_must_not_span_a_tare(tmp_path):
    clock = Clock()
    utc = datetime.now(timezone.utc)
    with session(tmp_path, monotonic=clock) as backend:
        def add(kind, payload, seconds):
            clock.now = seconds
            backend.put(DeviceEvent("balance", kind, payload, utc + timedelta(seconds=seconds), seconds))

        for i in range(31):
            add("reading", BalanceSnapshot(D(".6"), "g", True), i / 2)
        add("command_requested", {"label": "tare"}, 15.1)
        add("command", {"label": "tare", "result": None}, 15.2)
        for i in range(32, 101):
            add("reading", BalanceSnapshot(D(0), "g", True), i / 2)
        backend_slope = backend.mass_rate_estimate().slope_g_h
        preview_slope = live_observations(backend)["mass_slope_g_h"]
        assert backend_slope == pytest.approx(0)
        assert preview_slope is None or preview_slope == pytest.approx(0)


def test_display_exception_cannot_end_the_refresh_chain():
    app = dashboard(AppleControlDashboard)
    calls, scheduled, stale = [], [], []
    app._display_failed = set()
    app._log = lambda *a, **k: None
    app.balance_dial = SimpleNamespace(mark_stale=lambda: stale.append(True))
    app.after = lambda *args: scheduled.append(args)

    def fail_draw(*args):
        calls.append(True)
        raise RuntimeError("injected drawing failure")

    app._display_reading = fail_draw
    app.events.put(DeviceEvent.now("balance", "reading", BalanceSnapshot(D(1), "g", True)))
    app._drain_events()
    assert calls and stale and "balance" in app._display_failed
    assert any(app._drain_events in item for item in scheduled)
    app._display_reading = lambda device, snapshot: calls.append(snapshot.value)
    app.events.put(DeviceEvent.now("balance", "reading", BalanceSnapshot(D(2), "g", True)))
    app._drain_events()
    assert calls == [True, D(2)] and "balance" not in app._display_failed


def test_repeat_enable_does_not_interrupt_existing_nonzero_ramp():
    gen, clock, runtime = plant(maximum=5)
    runtime.start_ramp(5, 40)
    clock.now = 1
    before = runtime.poll()
    assert before.operating_state is OperatingState.ON and before.setpoint_percent > 0
    with pytest.raises(ValueError):
        runtime.enable_output()
    after = runtime.poll()
    assert after.operating_state is OperatingState.ON and after.ramp_active


def test_control_monitor_only_keeps_existing_pdc_on():
    gen = SimulatedTruHeatGenerator(regulation_mode=RegulationMode.PDC,
                                    operating_state=OperatingState.ON, initial_percent=2)
    gen.settings = SimpleNamespace(writes_enabled=False, output_changes_enabled=False)
    runtime = UdcGeneratorRuntime(gen)
    for _ in range(3):
        assert runtime.poll().operating_state is OperatingState.ON
    assert not gen.commanded_raw_values


def test_control_already_overdue_at_poll_entry_trips():
    gen, clock, runtime = plant(maximum=5)
    runtime.start_ramp(5, 40)
    clock.now = 5
    after = runtime.poll()
    assert after.output_interlock and not any(gen.commanded_raw_values)
    assert after.operating_state is OperatingState.OFF


def test_control_mass_only_drift_can_still_update_calibration(trace):
    backend, plan, review, publish, width = trace
    shape = reconstruct_profile(review, fit_seconds=600)
    publish(3603, pulling=False, position=shape["tip_position_mm"], mass_extra=.25)
    saved = backend.trials.recalibrate(
        review, 5, limits=LIMITS, reason="Review probe", attached=True,
        regulation_stopped=True, references_unchanged=True, reconstruction=shape,
        incident=INCIDENTS[0])
    assert float(saved["state"]["prediction"]["mass_change_since_stop_g"]) == pytest.approx(.25)
    assert saved["state"]["original_baseline"] == review["state"]["original_baseline"]


def test_serial_guard_runs_after_mode_check_and_before_voltage_frame(monkeypatch):
    from unittest.mock import Mock
    from cz_control.devices.generator import SerialTruHeatGenerator, GeneratorSerialSettings
    from cz_control.devices.generator import serial_generator
    from cz_control.devices.generator.protocol import encode_frame

    fake = Mock(is_open=True)
    fake.read.return_value = encode_frame(0x4D, 0)
    monkeypatch.setattr(serial_generator.serial, "Serial", lambda **kwargs: fake)
    gen = SerialTruHeatGenerator(GeneratorSerialSettings(
        port="TEST", writes_enabled=True, max_power_percent=5, max_voltage_percent=50, trials=2))

    def reject_late_write():
        assert fake.read.call_count == 1
        assert fake.reset_input_buffer.call_count >= 2
        raise ValueError("late voltage write")

    with pytest.raises(ValueError, match="late voltage write"):
        gen.set_voltage_setpoint_percent(40, before_write=reject_late_write)
    fake.write.assert_called_once_with(encode_frame(0xCD))


def test_deadline_rechecked_during_driver_setup(monkeypatch):
    gen, clock, runtime = plant(maximum=5)
    runtime.start_ramp(5, 40)
    clock.now = 1
    original = gen.set_voltage_setpoint_percent

    def delayed_write(value, **kwargs):
        clock.now += 4
        return original(value, **kwargs)

    monkeypatch.setattr(gen, "set_voltage_setpoint_percent", delayed_write)
    with pytest.raises(ValueError, match="interrupted"):
        runtime.poll()
    assert not any(gen.commanded_raw_values)
    assert runtime.output_interlock and gen.operating_state is OperatingState.OFF


def test_monitor_connection_refuses_direct_commands():
    gen = SimulatedTruHeatGenerator(regulation_mode=RegulationMode.UDC,
                                    operating_state=OperatingState.ON, initial_percent=2)
    gen.settings = SimpleNamespace(writes_enabled=False, output_changes_enabled=False)
    runtime = UdcGeneratorRuntime(gen)
    for action in (runtime.enable_output, runtime.disable_output, lambda: runtime.start_ramp(2, 1)):
        with pytest.raises(ValueError, match="locked"):
            action()
    assert not gen.commanded_raw_values and gen.operating_state is OperatingState.ON


def test_latched_fault_between_last_review_and_record_submission(trace, monkeypatch):
    backend, plan, review, publish, width = trace
    shape = reconstruct_profile(review, fit_seconds=600)
    append = backend.append_trial_event

    def interleaved_submit(payload, **options):
        # Both events reach the worker cache after DB verification. This test
        # must not depend on how quickly the recorder commits those events.
        event = backend.latest("generator")
        backend.put(replace(event, payload=replace(event.payload, output_interlock="trip")))
        publish(3603, pulling=False, position=shape["tip_position_mm"])
        return append(payload, **options)

    monkeypatch.setattr(backend, "append_trial_event", interleaved_submit)
    with pytest.raises(ValueError, match="generator fault"):
        backend.trials.recalibrate(
            review, 5, limits=LIMITS, reason="Offline test", attached=True,
            regulation_stopped=True, references_unchanged=True, reconstruction=shape,
            incident=INCIDENTS[0])
    assert backend.trials.current["hash"] == review["hash"]


def test_reference_cancellation_failure_and_recovery(tmp_path):
    with session(tmp_path) as backend:
        readings(backend)

        def tare(kind, token):
            backend.put(DeviceEvent.now("balance", kind, {"label": "tare", "request_id": token}))

        tare("command_requested", "1")
        tare("command_requested", "2")
        tare("reference_cancelled", "1")
        assert not live_observations(backend)["monitoring"]
        tare("reference_failed", "2")
        tare("command", "1")  # delayed duplicate from the earlier command
        readings(backend)
        assert not live_observations(backend)["monitoring"]
        tare("command_requested", "3")
        tare("command", "3")
        assert not live_observations(backend)["monitoring"]
        readings(backend)
        assert live_observations(backend)["monitoring"]
        tare("command_requested", "4")
        tare("reference_cancelled", "4")
        assert live_observations(backend)["monitoring"]


def test_header_preserves_latched_trip_and_disables_enable_on_stale_feedback():
    from cz_control.gui.generator_controls import generator_summary
    from cz_control.gui.theme import RED

    generator = SimulatedTruHeatGenerator(regulation_mode=RegulationMode.UDC)
    sample = UdcGeneratorRuntime(generator).poll()
    feedback = DeviceEvent.now("generator", "reading", sample)
    now = feedback.monotonic_s
    assert generator_summary(feedback, feedback, now, configured=True)[2]
    fault = replace(feedback, payload=replace(sample, output_interlock="review required"))
    text, color, ready = generator_summary(fault, fault, now + 4, configured=True)
    assert "STALE" in text and "REVIEW" in text and "4.0 s" in text
    assert color == RED and not ready
    fault = replace(feedback, payload=replace(sample, fault_function=519, fault_number=50))
    text, color, ready = generator_summary(fault, fault, now, configured=True)
    assert "51950" in text and color == RED and not ready
    assert not generator_summary(feedback, feedback, now, configured=True, display_failed=True)[2]


def test_stop_requires_a_later_stationary_position_for_calibration():
    from cz_control.gui.runtime import TranslationSnapshot
    app = dashboard(AppleControlDashboard)
    app._display_reading = lambda *a: None
    app._log = lambda *a, **k: None
    app._calibration_waiting_for_stop = True
    stop = DeviceEvent.now("translation", "command", {"label": "stop calibration jog"})
    app._handle_event(stop)
    still = TranslationSnapshot(D("-12"), D(0), 0)
    old = replace(stop, kind="reading", payload=still, monotonic_s=stop.monotonic_s - 1)
    app._handle_event(old)
    assert app._calibration_waiting_for_position and "translation" not in app._latest
    app._handle_event(replace(old, monotonic_s=stop.monotonic_s + 1,
                              payload=replace(still, velocity_mm_per_min=D("0.1"))))
    assert app._calibration_waiting_for_position
    app._handle_event(replace(old, monotonic_s=stop.monotonic_s + 2))
    assert not app._calibration_waiting_for_position


def test_full_mailbox_cannot_hide_handoff_or_shutdown_receipts(tmp_path):
    with session(tmp_path, notification_size=1) as backend:
        backend.put(DeviceEvent.now("generator", "command", {"label": "hold ramp"}))
        backend.put(DeviceEvent.now("generator", "shutdown_result", {"error": "OFF unconfirmed"}))
        ready = DeviceEvent.now("system", "session_ready", object())
        backend.put(ready)
        assert backend.get_nowait() is ready
        assert backend.shutdown_errors == {"generator": "OFF unconfirmed"}
        assert backend.get_nowait().kind == "command"


def test_rejected_tare_never_creates_a_pending_reference(tmp_path):
    with session(tmp_path) as backend:
        readings(backend)
        worker = DeviceWorker("balance", None, lambda _: None, backend, interval_seconds=1)
        worker._thread = SimpleNamespace(is_alive=lambda: True)
        for _ in range(worker._commands.maxsize):
            worker.submit("check", lambda _: None)
        with pytest.raises(RuntimeError, match="queue is full"):
            worker.submit("tare", lambda _: None)
        assert fresh_snapshot(backend)["reference_epochs"]["balance"] == 0
        worker._cancel_pending()
        worker.submit("tare", lambda _: None)
        worker._cancel_pending()
        assert fresh_snapshot(backend)["reference_epochs"]["balance"] == 1


def test_position_jitter_is_not_a_reversal_and_does_not_move_the_peak():
    from cz_control.gui.alignment_safety import AlignmentGuard
    guard = AlignmentGuard("-100")
    for reading in ("-100.002", "-100.000", "-99.999", "-100.002", "-100.004"):
        assert not guard.observe("translation", "reading", {"position_mm": reading})
    assert guard.observe("translation", "reading", {"position_mm": "-100.005"}) == "reverse_motion"
    assert guard.observe("translation", "reading", {"position_mm": None}) == "invalid_position"


def test_reference_commit_rechecks_upward_travel_permission(trace, monkeypatch):
    backend, plan, review, publish, width = trace
    shape = reconstruct_profile(review, fit_seconds=600)
    append = backend.append_trial_event

    def change_permission(payload, **options):
        sample = backend.latest("translation")
        changed = replace(sample.payload.limit_status, ready=False, configured=False)
        backend.put(replace(sample, payload=replace(sample.payload, limit_status=changed)))
        return append(payload, **options)

    monkeypatch.setattr(backend, "append_trial_event", change_permission)
    with pytest.raises(ValueError, match="hardware limits"):
        backend.trials.recalibrate(
            review, 5, limits=LIMITS, reason="Offline test", attached=True,
            regulation_stopped=True, references_unchanged=True, reconstruction=shape,
            incident=INCIDENTS[0])
    assert backend.trials.current["hash"] == review["hash"]
