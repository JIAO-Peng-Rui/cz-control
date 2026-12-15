"""The lab PC check must stay isolated and report gaps in simulated data."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from cz_control.gui.backend import SessionBackend

source = Path(__file__).resolve().parents[2] / "tools" / "check_workstation.py"
spec = importlib.util.spec_from_file_location("check_workstation", source)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_workstation_check_measures_the_mapped_content_above_taskbar(monkeypatch, capsys):
    desktop = SimpleNamespace(top=0, width=1920, height=1032)
    monkeypatch.setattr(check, "windows_desktop", lambda w, h: desktop)
    app = SimpleNamespace(winfo_screenwidth=lambda: 1920, winfo_screenheight=lambda: 1080,
                          winfo_rooty=lambda: 76, winfo_height=lambda: 936)
    check.check_windows_clearance(app)
    assert "space below window content 20 px" in capsys.readouterr().out
    app.winfo_height = lambda: 992
    with pytest.raises(RuntimeError, match="Windows work area"):
        check.check_windows_clearance(app)


def test_workstation_check_catches_a_hidden_card_and_stop_clipped_by_an_ancestor():
    def frame(y, h, parent=None):
        return SimpleNamespace(winfo_rootx=lambda: 0, winfo_rooty=lambda: y, master=parent,
                               winfo_width=lambda: 100, winfo_height=lambda: h)

    card = frame(100, 300)
    form = frame(200, 220, card)
    button = frame(360, 40, form)
    button.cget = lambda option: "Stop"
    button.winfo_ismapped = lambda: True
    button.winfo_reqwidth = lambda: 100
    button.winfo_reqheight = lambda: 40
    check.check_visible_control(button)
    button.winfo_rooty = lambda: 361
    with pytest.raises(RuntimeError, match="Stop is clipped"):
        check.check_visible_control(button)
    button.winfo_ismapped = lambda: False
    with pytest.raises(RuntimeError, match="Stop is hidden"):
        check.check_visible_control(button)


def test_full_hd_workstation_requires_both_rows_after_returning_to_setup(monkeypatch):
    seen = []
    monkeypatch.setattr(check, "check_visible_control", seen.append)
    app = SimpleNamespace(
        _switch_workspace=seen.append, update_idletasks=lambda: None,
        winfo_width=lambda: 1600, winfo_height=lambda: 936, _manual_layout="beside",
        ramp_button="Ramp", hold_button="Hold", output_off_button="OFF", tare_button="Tare",
        translation_mode_buttons=("Manual", "Auto", "Step"), translation_stop_button="Stop",
        rotation_stop_button="Safe stop",
    )
    check.check_manual_controls(app)
    assert seen == ["setup", "Ramp", "Hold", "OFF", "Tare", "Manual", "Auto", "Step", "Stop", "Safe stop"]
    app._manual_layout = "tabs"
    with pytest.raises(RuntimeError, match="all four instruments"):
        check.check_manual_controls(app)


def test_check_ignores_saved_ports_and_cannot_build_real_devices(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Workstation check tried to use a physical connection or setting")

    for name in ("load_connection_addresses", "load_translation_limits", "SerialBalance",
                 "SerialTruHeatGenerator", "SerialRotationMotor", "TcpMCodeTransport"):
        monkeypatch.setattr(check.cli, name, forbidden)
    monkeypatch.setattr(check.sys, "argv", ["test", "--physical", "--allow-controls"])
    session = SessionBackend(simulation=True, temporary=True)
    try:
        settings, workers = check.simulated_workers(session)
        assert not settings.allow_controls and not settings.translation_host
        assert workers["balance"].interval_seconds == session.growth_sampling.sample_period_seconds == 0.5
        assert set(workers) == {"generator", "balance", "rotation", "translation"}
        assert all(worker.events is session and not worker.running for worker in workers.values())
    finally:
        session.close()


def test_dashboard_check_disables_connection_changes_and_detects_a_stall(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: 0.0)
    monkeypatch.setattr(check, "time", clock)
    pages = []

    class Dashboard:
        def __init__(self, workers, session, **options):
            assert options["simulation"] and not options["controls_enabled"]
            assert options["session_builder"] is options["device_discovery"] is None
            self.events = session

        def _switch_workspace(self, page):
            self._workspace_mode = page
            pages.append(page)

        def after(self, delay, callback):
            self.tick = callback

        def mainloop(self):
            for stamp in (3, 6, 9, 10):
                clock.monotonic = lambda: stamp
                self.tick()

        def title(self, *args): pass
        def protocol(self, *args): pass
        def quit(self): pass
        def destroy(self): pass
        def winfo_width(self): return 1400
        def winfo_height(self): return 900
        def winfo_screenwidth(self): return 1920
        def winfo_screenheight(self): return 1080

    monkeypatch.setattr(check.cli, "ControlDashboard", Dashboard)
    with pytest.raises(RuntimeError, match="without responding"):
        check.exercise_dashboard(object(), check.cli.ConnectionSettings(), {}, 10)
    assert pages == ["growth", "materials", "setup"]


@pytest.mark.parametrize(("stamps", "error"), [
    ([], "Too few"), ([0, 0, 0, 0], "time gap"), ([0, 0.5, 1, 3], "time gap"),
    ([0, 0.5, 1, 1.5], "stale"),
])
def test_check_rejects_bad_acquisition_and_stale_fit(stamps, error):
    workers = {key: SimpleNamespace(interval_seconds=0.5)
               for key in ("balance", "generator", "rotation", "translation")}
    session = SimpleNamespace(history=lambda channel: [(t, 0) for t in stamps],
                              mass_rate_estimate=lambda: SimpleNamespace(status="stale"))
    with pytest.raises(RuntimeError, match=error):
        check.check_monitoring(session, workers, 2)
