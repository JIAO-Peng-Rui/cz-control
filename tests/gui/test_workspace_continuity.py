"""Navigation must never change a running session or interrupt its data flow."""

from decimal import Decimal
from queue import Queue
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import SimulatedTruHeatGenerator
from cz_control.devices.translation import SimulatedTranslationController
from cz_control.gui import app as app_module
from cz_control.gui.app import ControlDashboard
from cz_control.gui.apple_shell import AppleControlDashboard
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent, DeviceWorker, GeneratorRuntime, TimeSeries, poll_translation
from cz_control.gui.step_insertion import StepPermit, TranslationRuntime


class View:
    def __init__(self):
        self.visible = False

    def grid(self):
        self.visible = True

    def grid_remove(self):
        self.visible = False

    def configure(self, **options):
        pass


class Clock:
    now = 0.

    def __call__(self):
        return self.now


def dashboard(dashboard_type=ControlDashboard):
    app = SimpleNamespace(_workspace_mode="setup", _step_running=True,
        _setup_workspace_widgets=[View(), View()], growth_workspace=View(), materials_workspace=View(),
        setup_workspace_button=View(), growth_workspace_button=View(), materials_workspace_button=View(),
        _closing=False, _discovery_events=Queue(), events=Queue(), _latest={}, simulation=True,
        _calibration_waiting_for_position=False, _step_permit=None, after=lambda *args: None,
        _set_status=lambda *args: None, _check_translation_startup_safety=lambda snapshot: None)
    if dashboard_type is AppleControlDashboard:
        # Exercise the actual subclass/super navigation without creating a Tk
        # interpreter or connecting instruments in the test runner.
        preview = AppleControlDashboard.__new__(AppleControlDashboard)
        preview.__dict__.update(app.__dict__)
        preview.tk = SimpleNamespace()
        preview._workspace_title = SimpleNamespace(set=lambda value: None)
        preview._workspace_subtitle = SimpleNamespace(set=lambda value: None)
        app = preview
    app._handle_event = lambda event: ControlDashboard._handle_event(app, event)
    app._drain_events = lambda: ControlDashboard._drain_events(app)
    return app


@pytest.mark.parametrize("dashboard_type", [ControlDashboard, AppleControlDashboard])
def test_ramp_step_heartbeat_and_telemetry_survive_navigation_with_same_timebase(monkeypatch, dashboard_type):
    clock = Clock()
    monkeypatch.setattr(app_module, "time", SimpleNamespace(monotonic=clock))
    app = dashboard(dashboard_type)
    app.started_at = clock()
    app._power_actual, app._power_setpoint, app._weight = (TimeSeries(900) for _ in range(3))
    for key in ("generator_target_metric", "generator_setpoint_metric", "generator_actual_metric",
                "generator_detail", "balance_metric", "balance_detail"):
        setattr(app, key, SimpleNamespace(set=lambda value: None))
    app.balance_dial = SimpleNamespace(set_reading=lambda *args: None)
    app.process_chart = SimpleNamespace(set_series=lambda *args: None)
    app._redraw_process_chart = lambda: ControlDashboard._redraw_process_chart(app)
    translations = []
    def display(device, snapshot):
        if device == "translation":
            translations.append(snapshot)
        else:
            ControlDashboard._display_reading(app, device, snapshot)
    app._display_reading = display

    generator = GeneratorRuntime(SimulatedTruHeatGenerator(max_power_percent=Decimal(2)), monotonic=clock)
    generator.start_ramp("1", "36")  # 100 seconds; independent of the selected workspace.
    axis = SimulatedTranslationController(monotonic=clock)
    translation = TranslationRuntime(axis, Decimal(-300), Decimal(20), monotonic=clock)
    plan = translation.prepare_step_plan(Decimal(-20), Decimal(120))
    permit = app._step_permit = StepPermit(clock())
    translation.start_step(plan, permit)
    original_plan = translation._plan
    app.workers = {"generator": generator, "translation": translation}
    original_workers = app.workers
    phases = set()
    for second in range(1, 121):
        clock.now = second
        dashboard_type._switch_workspace(app, ("materials", "growth", "setup")[second % 3])
        # The real event pump supplies the heartbeat even with Setup hidden.
        ControlDashboard._drain_events(app)
        app.events.put(DeviceEvent.now("generator", "reading", generator.poll()))
        app.events.put(DeviceEvent.now("balance", "reading", BalanceSnapshot(Decimal(second), "g", True)))
        app.events.put(DeviceEvent.now("translation", "reading", poll_translation(translation)))
        ControlDashboard._drain_events(app)
        phases.add(translation.step_progress.phase)
        assert app.workers is original_workers
        assert app.started_at == 0
        assert translation._plan is original_plan
        assert not permit.cancelled.is_set()

    assert {"moving", "waiting", "complete"} <= phases
    assert translation.step_progress.completed == 2
    assert axis.read_position().mm == -20
    assert not generator.poll().ramp_active
    assert generator.poll().setpoint_percent == pytest.approx(Decimal(1), abs=Decimal("0.03"))
    assert len(translations) == 120
    assert app._weight.points() == tuple((float(second), float(second)) for second in range(1, 121))
    assert len(app._power_actual.points()) == len(app._power_setpoint.points()) == 120
    assert all(a[1] <= b[1] for a, b in zip(app._power_setpoint.points(), app._power_setpoint.points()[1:]))
    dashboard_type._switch_workspace(app, "setup")
    assert app._latest["translation"] is translations[-1]
    assert len(app._weight.points()) == 120


@pytest.mark.parametrize("dashboard_type", [ControlDashboard, AppleControlDashboard])
def test_actual_background_worker_keeps_polling_and_processing_commands_in_hidden_views(dashboard_type):
    app = dashboard(dashboard_type)
    app._step_permit = None
    received = []
    app._display_reading = lambda device, reading: received.append(reading)
    device = SimpleNamespace(count=0, multiplier=1)
    def poll(device):
        device.count += 1
        return device.count, device.multiplier
    worker = DeviceWorker("balance", device, poll, app.events, interval_seconds=.005)
    app.workers = {"balance": worker}
    worker.start()
    try:
        for index, mode in enumerate(("materials", "growth", "setup", "materials", "growth", "setup")):
            dashboard_type._switch_workspace(app, mode)
            worker.submit("update", lambda device, value=index + 2: setattr(device, "multiplier", value))
            # Wait for the command's following poll, without sleeps or discarding readings.
            while True:
                event = app.events.get(timeout=2)
                if event.kind == "reading":
                    ControlDashboard._handle_event(app, event)
                    if event.payload[1] == index + 2:
                        break
            assert worker.running
            assert app.workers["balance"] is worker
        assert [reading[0] for reading in received] == list(range(1, len(received) + 1))
        assert received[-1][1] == 7
    finally:
        worker.stop()
