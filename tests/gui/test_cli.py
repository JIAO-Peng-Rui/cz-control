from decimal import Decimal
from queue import Queue
from types import SimpleNamespace

import pytest

from cz_control.gui.app import ConnectionSettings, translation_recovery_target
from cz_control.gui.cli import _build_workers
from cz_control.gui import cli
from cz_control.gui.runtime import DeviceEvent


@pytest.fixture(autouse=True)
def isolated_recordings(monkeypatch,tmp_path):
    monkeypatch.setattr(cli,"default_recording_directory",lambda:tmp_path/"recordings")


def test_help_prints_percentage_units_without_opening_a_session(capsys):
    with pytest.raises(SystemExit) as result:
        cli.build_parser().parse_args(["--help"])
    assert result.value.code == 0
    usage = " ".join(capsys.readouterr().out.split())
    assert "UDC voltage ceiling (%)" in usage
    assert "Sustained I/U change from reference (%)" in usage


def test_current_translation_range_is_fixed_in_gui_defaults() -> None:
    settings = ConnectionSettings()

    assert settings.minimum_position == Decimal("-300")
    assert settings.maximum_position == Decimal("20")


def test_translation_recovery_selects_nearest_boundary_and_direction() -> None:
    minimum = Decimal("-300")
    maximum = Decimal("20")

    assert translation_recovery_target(Decimal("-301"), minimum, maximum) == (
        minimum,
        "up",
    )
    assert translation_recovery_target(Decimal("21"), minimum, maximum) == (
        maximum,
        "down",
    )
    assert translation_recovery_target(Decimal("0"), minimum, maximum) is None


def test_simulation_session_builds_all_devices_as_writable() -> None:
    workers, writable = _build_workers(
        True,
        ConnectionSettings(maximum_power=Decimal("3")),
        Queue[DeviceEvent](),
        poll_interval=1,
        balance_interval=0.5,
        setpoint_scale=4095,
        max_rotation_rpm=100,
    )

    assert set(workers) == {"generator", "balance", "translation", "rotation"}
    assert writable == set(workers)


def test_unconfigured_physical_session_has_no_serial_devices() -> None:
    workers, writable = _build_workers(
        False,
        ConnectionSettings(translation_host=""),
        Queue[DeviceEvent](),
        poll_interval=1,
        balance_interval=0.5,
        setpoint_scale=4095,
        max_rotation_rpm=100,
    )

    assert workers == {}
    assert writable == set()


@pytest.mark.parametrize("physical", [False, True])
def test_launch_loads_confirmed_addresses_but_never_restores_write_permissions(monkeypatch, physical):
    saved = dict(generator_port="COM7", balance_port="COM8", rotation_port="COM9",
                 translation_host="192.168.33.9", translation_port=504)
    monkeypatch.setattr(cli, "load_connection_addresses", lambda: saved)
    monkeypatch.setattr(cli, "load_translation_limits", lambda: (Decimal(-300), Decimal(20)))
    monkeypatch.setattr(cli.sys, "argv", ["cz-gui"] + (["--physical"] if physical else []))
    builds, dashboards = [], []
    def build(simulation, settings, events, **kwargs):
        builds.append(simulation)
        assert simulation, "physical devices must resolve in background before workers are built"
        return {}, set()
    monkeypatch.setattr(cli, "_build_workers", build)
    def dashboard(*args, **kwargs):
        dashboards.append(kwargs)
        return SimpleNamespace(mainloop=lambda: None)
    monkeypatch.setattr(cli, "ControlDashboard", dashboard)
    cli.main()
    settings = dashboards[0]["connection_settings"]
    assert all(getattr(settings, key) == value for key, value in saved.items())
    assert settings.allow_controls is False
    assert dashboards[0]["simulation"] is (not physical)
    assert dashboards[0]["initial_physical"] is physical
    assert builds == ([] if physical else [True])


def test_explicit_cli_addresses_override_cache(monkeypatch):
    monkeypatch.setattr(cli, "load_connection_addresses", lambda: dict(generator_port="old", translation_host="old-host"))
    monkeypatch.setattr(cli, "load_translation_limits", lambda: (Decimal(-300), Decimal(20)))
    monkeypatch.setattr(cli.sys, "argv", ["cz-gui", "--physical", "--generator-port", "COM12",
        "--translation-host", "192.168.33.12", "--translation-port", "505"])
    captured = []
    monkeypatch.setattr(cli, "ControlDashboard", lambda *args, **kwargs:
        captured.append(kwargs) or SimpleNamespace(mainloop=lambda: None))
    cli.main()
    settings = captured[0]["connection_settings"]
    assert (settings.generator_port, settings.translation_host, settings.translation_port) == ("COM12", "192.168.33.12", 505)


def test_corrupt_saved_addresses_do_not_prevent_launch(monkeypatch, capsys):
    def corrupt():
        raise ValueError("broken addresses file")
    monkeypatch.setattr(cli, "load_connection_addresses", corrupt)
    monkeypatch.setattr(cli, "load_translation_limits", lambda: (Decimal(-300), Decimal(20)))
    monkeypatch.setattr(cli.sys, "argv", ["cz-gui", "--physical"])
    captured = []
    monkeypatch.setattr(cli, "ControlDashboard", lambda *args, **kwargs:
        captured.append(kwargs) or SimpleNamespace(mainloop=lambda: None))
    cli.main()
    assert "saved addresses will be ignored" in capsys.readouterr().err
    assert captured[0]["connection_settings"].translation_host == "192.168.33.1"
