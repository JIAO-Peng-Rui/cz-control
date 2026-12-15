"""Test background scan/UI coordination without needing a native display."""

from decimal import Decimal
from queue import Queue
from threading import Event, get_ident
from types import SimpleNamespace

from cz_control.gui.app import ConnectionSettings, ControlDashboard
from cz_control.gui.discovery import DiscoveredDevices, DiscoveredPorts, TranslationEndpoint
from cz_control.gui.settings import load_connection_addresses
from cz_control.gui.runtime import DeviceEvent


class Entry:
    def __init__(self, value=""):
        self.value = value
        self.flags = set()

    def get(self):
        return self.value

    def state(self, flags):
        for flag in flags:
            if flag.startswith("!"):
                self.flags.discard(flag[1:])
            else:
                self.flags.add(flag)

    def delete(self, *args):
        self.value = ""

    def insert(self, _index, value):
        self.value = value


class Widget:
    def __init__(self):
        self.config = {}

    def configure(self, **kwargs):
        self.config.update(kwargs)


class Status:
    def __init__(self):
        self.value = ""

    def set(self, value):
        self.value = value


def dashboard():
    # Exercise the actual handlers; only replace the Tk widgets and log sink.
    app = SimpleNamespace(
        connection_settings=ConnectionSettings(generator_port="old"),
        _session_connection_settings=ConnectionSettings(generator_port="active"),
        simulation=True, workers={}, _discovery_active=False,
        _discovery_cancel=Event(), _discovery_events=Queue(),
        _switching_session=False, _closing=False,
        _connection_fields={
            key: Entry(value) for key, value in (
                ("generator_port", "old"), ("balance_port", ""),
                ("rotation_port", ""), ("translation_host", "192.168.33.1"),
                ("translation_port", "503"), ("minimum_position", "-300"),
                ("maximum_position", "20"),
            )
        },
        _connection_actions=[Widget()], _connection_scan_button=Widget(),
        _connection_scan_status=Status(), reports=[], log=[],
        _last_discovery_result=None, _translation_help_needed=False,
        _translation_help_banner=None,
    )
    app._set_discovery_busy = lambda busy: ControlDashboard._set_discovery_busy(app, busy)
    app._set_discovery_report = app.reports.append
    app._refresh_translation_help_banner = lambda: ControlDashboard._refresh_translation_help_banner(app)
    app._log = lambda message, **kwargs: app.log.append(message)
    return app


def enable_address_cache(app, path):
    app._connection_cache_enabled = True
    app._connection_cache_path = path
    app._saved_connection_addresses = {}
    app._address_cache_warning = ""
    app._confirmed_addresses = ControlDashboard._confirmed_addresses
    app._remember_connections = lambda updates: ControlDashboard._remember_connections(app, updates)


def test_startup_check_passes_previous_ports_while_explicit_detection_remains_full_scan(monkeypatch):
    from cz_control.gui import app as app_module
    app = dashboard()
    class ImmediateThread:
        def __init__(self, *, target, **kwargs):
            self.target = target
        def start(self):
            self.target()
    monkeypatch.setattr(app_module, "Thread", ImmediateThread)
    calls = []
    app.device_discovery = lambda **kwargs: calls.append(kwargs) or DiscoveredDevices(DiscoveredPorts())
    ControlDashboard._begin_device_discovery(app, "192.168.33.1", 503, prefer_saved=True)
    assert calls[0]["prefer_saved"] is True
    assert calls[0]["preferred_serial"]["generator"] == "old"
    app._discovery_active = False
    ControlDashboard._begin_device_discovery(app, "192.168.33.1", 503)
    assert not calls[1].get("prefer_saved", False)


def test_only_verified_unambiguous_scan_results_are_saved(tmp_path):
    app = dashboard()
    path = tmp_path / "devices.json"
    enable_address_cache(app, path)
    result = DiscoveredDevices(DiscoveredPorts(generator="COM7"), translations=(
        TranslationEndpoint("192.168.33.9", 503, "LMDCE423", "5.017"),))
    ControlDashboard._finish_device_discovery(app, result)
    assert load_connection_addresses(path) == {"generator_port": "COM7",
        "translation_host": "192.168.33.9", "translation_port": 503}
    # Missing matches, ambiguous motors, or cancelled scans cannot overwrite good addresses.
    for result in (DiscoveredDevices(DiscoveredPorts()), DiscoveredDevices(DiscoveredPorts(), translations=(
        TranslationEndpoint("host1", 503, "LMDCE423", "5.017"),
        TranslationEndpoint("host2", 503, "LMDCE423", "5.017"))),
        DiscoveredDevices(DiscoveredPorts(generator="unverified"), cancelled=True)):
        ControlDashboard._finish_device_discovery(app, result)
    assert load_connection_addresses(path)["generator_port"] == "COM7"
    assert load_connection_addresses(path)["translation_host"] == "192.168.33.9"


def test_readings_remember_active_physical_port_not_draft_or_demo(tmp_path):
    app = dashboard()
    path = tmp_path / "devices.json"
    enable_address_cache(app, path)
    app._latest = {}
    app._set_status = lambda *args: None
    app._display_reading = lambda *args: None
    event = DeviceEvent.now("generator", "reading", object())
    ControlDashboard._handle_event(app, event)
    assert not path.exists()
    app.simulation = False
    ControlDashboard._handle_event(app, event)
    assert load_connection_addresses(path) == {"generator_port": "active"}


def test_address_cache_write_failure_does_not_break_connected_session(monkeypatch, tmp_path):
    from cz_control.gui import app as app_module
    app = dashboard()
    enable_address_cache(app, tmp_path / "devices.json")
    def unwritable(*args, **kwargs):
        raise OSError("folder is read only")
    monkeypatch.setattr(app_module, "save_connection_addresses", unwritable)
    app._remember_connections({"generator_port": "COM7"})
    app._remember_connections({"generator_port": "COM7"})
    assert len(app.log) == 1
    assert "could not be saved" in app.log[0]


def test_scan_is_background_only_and_ui_applies_results_on_completion() -> None:
    app = dashboard()
    started, release = Event(), Event()
    thread_ids = []

    def discover(**kwargs):
        thread_ids.append(get_ident())
        started.set()
        kwargs["progress"]("checking COM9")
        assert release.wait(2)
        return DiscoveredDevices(DiscoveredPorts(generator="COM9"))

    app.device_discovery = discover
    ControlDashboard._begin_device_discovery(app, "192.168.33.1", 503)
    assert started.wait(2)
    assert thread_ids != [get_ident()]
    assert app._discovery_active
    assert app._connection_actions[0].config["state"] == "disabled"
    assert "disabled" in app._connection_fields["generator_port"].flags
    assert app._connection_fields["generator_port"].get() == "old"
    # A second click cannot start another overlapping scan.
    ControlDashboard._begin_device_discovery(app, "192.168.33.1", 503)
    assert len(thread_ids) == 1
    release.set()
    progress = app._discovery_events.get(timeout=2)
    assert progress.kind == "device_scan_progress"
    ready = app._discovery_events.get(timeout=2)
    assert ready.kind == "device_scan_ready"
    assert app._connection_fields["generator_port"].get() == "old"

    ControlDashboard._finish_device_discovery(app, ready.payload)

    assert app._connection_fields["generator_port"].get() == "COM9"
    assert app._connection_actions[0].config["state"] == "normal"
    assert "disabled" not in app._connection_fields["generator_port"].flags
    assert app._connection_fields["minimum_position"].get() == "-300"
    assert app.connection_settings.minimum_position == Decimal("-300")
    assert not app._discovery_active


def test_late_cancel_discards_completed_results_even_if_dialog_closed() -> None:
    app = dashboard()
    app._discovery_active = True
    app._discovery_cancel.set()
    app._connection_fields = {}
    app._connection_scan_status = None
    app._connection_scan_button = None

    ControlDashboard._finish_device_discovery(
        app, DiscoveredDevices(DiscoveredPorts(generator="COM9"))
    )

    assert app.connection_settings.generator_port == "old"
    assert "cancelled" in app.reports[-1]


def test_active_worker_reservations_use_actual_session_not_new_draft_settings() -> None:
    app = dashboard()
    app.simulation = False
    app.workers = {"generator": SimpleNamespace(running=True)}
    requests = Queue()

    def discover(**kwargs):
        requests.put(kwargs)
        return DiscoveredDevices(DiscoveredPorts())

    app.device_discovery = discover
    ControlDashboard._begin_device_discovery(app, "192.168.33.1", 503)

    request = requests.get(timeout=2)
    assert request["reserved_serial"] == ("active",)
    assert app._discovery_events.get(timeout=2).kind == "device_scan_ready"


def test_background_scan_error_restores_panel_without_changing_addresses() -> None:
    app = dashboard()

    def discover(**kwargs):
        raise OSError("port inventory unavailable")

    app.device_discovery = discover
    ControlDashboard._begin_device_discovery(app, "192.168.33.1", 503)
    error = app._discovery_events.get(timeout=2)
    ControlDashboard._handle_event(app, error)

    assert not app._discovery_active
    assert app._connection_actions[0].config["state"] == "normal"
    assert app.connection_settings.generator_port == "old"
    assert "unavailable" in app.reports[-1]


def test_missing_translation_prompts_for_network_setup_and_success_clears_prompt() -> None:
    class Banner:
        visible = False

        def grid(self):
            self.visible = True

        def grid_remove(self):
            self.visible = False

    app = dashboard()
    app._translation_help_banner = Banner()
    missing = DiscoveredDevices(DiscoveredPorts(generator="COM9"))

    ControlDashboard._finish_device_discovery(app, missing)

    assert app._translation_help_banner.visible
    assert app._last_discovery_result is missing
    assert "Network setup help" in app._connection_scan_status.value

    found = DiscoveredDevices(
        DiscoveredPorts(generator="COM9"),
        translations=(TranslationEndpoint("192.168.33.1", 503, "MDI341", "1.0"),),
    )
    ControlDashboard._finish_device_discovery(app, found)

    assert not app._translation_help_banner.visible
    assert "not detected" not in app._connection_scan_status.value


def test_skipped_live_translation_does_not_trigger_missing_device_prompt() -> None:
    app = dashboard()
    app.simulation = False
    app.workers = {"translation": SimpleNamespace(running=True)}

    ControlDashboard._finish_device_discovery(app, DiscoveredDevices(DiscoveredPorts()))

    assert app._translation_help_needed is False
