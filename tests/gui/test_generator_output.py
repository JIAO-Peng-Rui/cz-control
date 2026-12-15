from decimal import Decimal
from queue import Queue
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import FaultSummary, OperatingState, SimulatedTruHeatGenerator
from cz_control.gui.app import ControlDashboard
from cz_control.gui.generator_controls import counts_to_percent, target_preview
from cz_control.gui.runtime import GeneratorRuntime


class Plant(SimulatedTruHeatGenerator):
    fault = 0

    def __init__(self):
        super().__init__(max_power_percent=5)
        self.transitions = []

    def read_fault_summary(self):
        return FaultSummary.now(int(bool(self.fault)), 519, self.fault)

    def enable_output(self):
        super().enable_output()
        self.transitions.append("on")

    def disable_output(self):
        super().disable_output()
        self.transitions.append("off")


def test_counts_input_matches_one_count_and_preserves_power_ceiling():
    assert counts_to_percent("1") == Decimal(100)/4095
    assert counts_to_percent("4095") == 100
    assert counts_to_percent("41", 5) == Decimal(4100)/4095
    assert "1.000%" in target_preview("1")
    for bad in ("1.5", "NaN", "Infinity", "-1", "4096", "", "0.02%"):
        with pytest.raises(ValueError):
            counts_to_percent(bad)
    with pytest.raises(ValueError, match="ceiling"):
        counts_to_percent("205", 5)


def test_fault_cancels_before_ramp_write_and_does_not_restart_when_cleared():
    plant = Plant()
    clock = SimpleNamespace(now=0)
    runtime = GeneratorRuntime(plant, monotonic=lambda:clock.now)
    runtime.enable_output()
    runtime.start_ramp(1, 3600)
    plant.fault = 50
    clock.now = 1
    first = runtime.poll()
    assert not first.ramp_active and first.setpoint_percent == 0
    assert first.fault_function == 519 and first.fault_number == 50
    assert first.operating_state is OperatingState.OFF and not first.switching_on
    assert "519/50" in first.output_interlock
    assert plant.transitions == ["on", "off"]
    plant.fault = 0
    for _ in range(10):
        assert runtime.poll().output_interlock
    assert plant.transitions == ["on", "off"]
    with pytest.raises(ValueError, match="manual review"):
        runtime.start_ramp(1, 10)
    runtime.enable_output()  # explicit operator action, zero setpoint, faults cleared
    assert not runtime.poll().output_interlock


def test_cleared_fault_allows_zero_ramp_without_automatically_reenabling():
    plant = Plant()
    clock = SimpleNamespace(now=0)
    runtime = GeneratorRuntime(plant, monotonic=lambda:clock.now)
    runtime.enable_output()
    plant.set_power_setpoint_percent(1)
    plant.fault = 50
    runtime.poll()
    plant.fault = 0
    runtime.start_ramp(0, 3600)
    clock.now = 2
    result = runtime.poll()
    assert result.setpoint_percent == 0 and not result.ramp_active
    assert result.output_interlock
    assert plant.operating_state is OperatingState.OFF
    assert plant.transitions == ["on", "off"]


def test_unexpected_off_and_feedback_loss_cancel_without_replaying_power(monkeypatch):
    plant = Plant()
    runtime = GeneratorRuntime(plant)
    runtime.enable_output()
    runtime.start_ramp(1, 1)
    plant.operating_state = OperatingState.OFF
    assert runtime.poll().output_interlock
    assert not runtime.poll().ramp_active
    runtime.enable_output()
    runtime.start_ramp(1, 1)
    with monkeypatch.context() as patch:
        patch.setattr(plant, "read_fault_summary", lambda: (_ for _ in ()).throw(TimeoutError("link lost")))
        with pytest.raises(TimeoutError):
            runtime.poll()
    result = runtime.poll()
    assert result.output_interlock and not result.ramp_active
    assert plant.transitions.count("on") == 2


def test_off_cancels_ramp_zeroes_stored_target_and_simulates_no_output():
    plant = Plant()
    runtime = GeneratorRuntime(plant)
    runtime.enable_output()
    plant.set_power_setpoint_percent(1)
    assert plant.read_actual_power_percent().percent == 1
    runtime.start_ramp(2, 1)
    runtime.disable_output()
    result = runtime.poll()
    assert not result.ramp_active and result.setpoint_percent == result.actual_power_percent == 0
    runtime.shutdown()
    assert plant.operating_state is OperatingState.OFF


def test_readonly_monitoring_and_shutdown_never_send_output_commands():
    plant = Plant()
    plant.settings = SimpleNamespace(output_changes_enabled=False, writes_enabled=False)
    plant.operating_state = OperatingState.ON
    plant.fault = 50
    runtime = GeneratorRuntime(plant)
    assert runtime.poll().output_interlock
    runtime.shutdown()
    assert plant.transitions == []


def test_output_off_uses_existing_priority_worker():
    commands = []
    app = SimpleNamespace(_growth_locked=False, events=Queue(),
        workers={"generator":SimpleNamespace(submit=lambda *a, **k:commands.append((a,k)))},
        _log=lambda *a, **k:None)
    app._submit = lambda *a, **k:ControlDashboard._submit(app, *a, **k)
    ControlDashboard._disable_generator_output(app)
    assert commands[0][0][0] == "output off"
    assert commands[0][1] == {"always_run":True}


def test_enable_confirmation_and_execution_recheck_session_ownership():
    commands = []
    confirmations = []
    app = SimpleNamespace(events=Queue(), _closing=False, _switching_session=False, _growth_locked=False,
        writable_devices={"generator"}, simulation=False, controls_enabled=True,
        _confirm_physical=lambda text:confirmations.append(text) or True,
        _submit=lambda *a, **k:commands.append(a))
    ControlDashboard._enable_generator_output(app)
    assert "ZERO" in confirmations[0] and len(commands) == 1
    app.controls_enabled = False
    with pytest.raises(ValueError, match="ownership"):
        commands[0][2](SimpleNamespace(enable_output=lambda:pytest.fail("must not enable")))
