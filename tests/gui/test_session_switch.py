"""Exercise the actual connection-switch callback without connecting devices."""

from decimal import Decimal
from queue import Queue
from types import SimpleNamespace

import pytest

from cz_control.gui import app as app_module
from cz_control.gui.app import ConnectionSettings, ControlDashboard
from cz_control.gui.discovery import DiscoveredDevices, DiscoveredPorts, TranslationEndpoint


class Widget:
    def __init__(self):
        self.calls = []

    def state(self, flags):
        self.calls.append(flags)

    def configure(self, **options):
        self.calls.append(options)


def dashboard(monkeypatch, *, confirmed=True, fail=False):
    actions, questions = [], []
    new_workers = {"translation": object(), "generator": object()}

    def builder(simulation, settings, events):
        actions.append(("build", simulation, settings, events))
        if fail:
            raise ValueError("Invalid fake connection settings")
        return new_workers, set(new_workers) if settings.allow_controls or simulation else set()

    class ImmediateThread:
        def __init__(self, *, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(app_module, "Thread", ImmediateThread)
    monkeypatch.setattr(app_module.messagebox, "askyesno",
                        lambda *args, **kw: questions.append((args, kw)) or confirmed)
    app = SimpleNamespace(
        session_builder=builder, _switching_session=False, _discovery_active=False,
        _physical_translation_limits=(Decimal("-275"), Decimal("45")),
        _step_running=False, _calibration_dialog=None, _limit_dialog=None,
        _jog_active=False, connection_button=Widget(), mode_badge=Widget(), events=Queue(),
        _refresh_control_gates=lambda: actions.append(("refresh_gates",)),
        _log=lambda *args, **kwargs: actions.append(("log", args, kwargs)),
        workers={"old": SimpleNamespace(stop=lambda **kwargs: actions.append(("stop_old", kwargs)))},
    )
    return app, actions, questions, new_workers


def test_unlock_reaches_confirmation_and_schedules_physical_reconnection(monkeypatch):
    app, actions, questions, workers = dashboard(monkeypatch)
    ControlDashboard._switch_session(app, False, ConnectionSettings(allow_controls=True))

    assert len(questions) == 1
    assert questions[0][0][0] == "Unlock physical controls?"
    assert "safety setup" in questions[0][0][1]
    build = next(action for action in actions if action[0] == "build")
    assert build[1] is False
    assert build[2].allow_controls is True
    assert (build[2].minimum_position, build[2].maximum_position) == app._physical_translation_limits
    assert any(action[0] == "stop_old" for action in actions)
    event = app.events.get_nowait()
    assert event.kind == "session_ready"
    assert event.payload[:4] == (False, build[2], workers, set(workers))
    assert app._switching_session


def test_declining_unlock_keeps_existing_session_and_workers(monkeypatch):
    app, actions, questions, _ = dashboard(monkeypatch, confirmed=False)
    ControlDashboard._switch_session(app, False, ConnectionSettings(allow_controls=True))
    assert len(questions) == 1
    assert not actions
    assert app.events.empty()
    assert not app._switching_session


@pytest.mark.parametrize("simulation", [True, False])
def test_demo_and_monitor_only_connections_do_not_ask_to_unlock(monkeypatch, simulation):
    app, _, questions, _ = dashboard(monkeypatch)
    ControlDashboard._switch_session(app, simulation, ConnectionSettings(allow_controls=False))
    assert not questions
    event = app.events.get_nowait()
    assert event.kind == "session_ready"
    assert event.payload[0] is simulation
    assert event.payload[3] == ({"translation", "generator"} if simulation else set())


def test_invalid_replacement_reports_error_without_stopping_existing_workers(monkeypatch):
    app, actions, _, _ = dashboard(monkeypatch, fail=True)
    ControlDashboard._switch_session(app, False, ConnectionSettings(allow_controls=True))
    event = app.events.get_nowait()
    assert event.kind == "session_error"
    assert "Invalid fake connection" in str(event.payload)
    assert not any(action[0] == "stop_old" for action in actions)


def test_physical_connection_closes_old_ports_then_verifies_before_building_workers(monkeypatch):
    app, actions, _, _ = dashboard(monkeypatch)
    app._connection_cache_enabled = True
    app._discovery_events = Queue()
    app._confirmed_addresses = ControlDashboard._confirmed_addresses
    old_worker = SimpleNamespace(running=True)
    def stop(**kwargs):
        actions.append(("stop_old",))
        old_worker.running = False
    old_worker.stop = stop
    app.workers = {"old": old_worker}
    def discover(**kwargs):
        assert old_worker.running is False
        assert kwargs["prefer_saved"] is True
        assert kwargs["preferred_serial"]["generator"] == "COM7"
        actions.append(("verify",))
        kwargs["progress"]("Checking remembered generator")
        return DiscoveredDevices(DiscoveredPorts(generator="COM17"),
            translations=(TranslationEndpoint("192.168.33.9", 503, "LMDCE423", "5.017"),))
    app.device_discovery = discover
    ControlDashboard._switch_session(app, False, ConnectionSettings(generator_port="COM7"))
    sequence = [action[0] for action in actions]
    assert sequence.index("stop_old") < sequence.index("verify") < sequence.index("build")
    ready = app.events.get_nowait()
    assert ready.kind == "session_ready"
    assert ready.payload[1].generator_port == "COM17"
    assert ready.payload[1].allow_controls is False
    verified = ready.payload[-1].get_nowait()
    assert verified.kind == "addresses_verified"
    assert verified.payload == {"generator_port": "COM17", "translation_host": "192.168.33.9", "translation_port": 503}


def test_physical_connection_cannot_probe_a_port_whose_worker_has_not_closed(monkeypatch):
    app, actions, _, _ = dashboard(monkeypatch)
    app._connection_cache_enabled = True
    app._discovery_events = Queue()
    app.workers["old"].running = True
    app.device_discovery = lambda **kwargs: pytest.fail("old port is still owned")
    ControlDashboard._switch_session(app, False, ConnectionSettings())
    event = app.events.get_nowait()
    assert event.kind == "session_error"
    assert "still closing" in str(event.payload)
    assert not any(action[0] == "build" for action in actions)


def test_demo_switch_does_not_close_recording_while_old_device_worker_still_runs(monkeypatch,tmp_path):
    from cz_control.gui.backend import SessionBackend
    app, _, _, _ = dashboard(monkeypatch)
    old_backend=SessionBackend(tmp_path);old_backend.start()
    app.events=old_backend
    app.workers["old"].running=True
    try:
        ControlDashboard._switch_session(app,True,ConnectionSettings())
        assert old_backend.get_nowait().kind=="session_error"
        assert old_backend.recorder.status.running
    finally:old_backend.close()


def test_closing_during_connection_check_never_builds_a_late_session(monkeypatch):
    app, actions, _, _ = dashboard(monkeypatch)
    app._connection_cache_enabled = True
    app._discovery_events = Queue()
    app.workers = {}
    def discover(**kwargs):
        kwargs["cancel"].set()
        return DiscoveredDevices(DiscoveredPorts(generator="COM7"), cancelled=True)
    app.device_discovery = discover
    ControlDashboard._switch_session(app, False, ConnectionSettings())
    assert not any(action[0] == "build" for action in actions)
    assert app.events.empty()
