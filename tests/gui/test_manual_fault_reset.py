"""Error treatment → Reset generator fault: the panel reset key's stand-in under RS232.

Operator-requested, one reset per confirmation, repeatable, and never an ON.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

import cz_control.gui.app as gui
from cz_control.devices.generator import OperatingState, RegulationMode, SimulatedTruHeatGenerator
from cz_control.gui.backend import SessionBackend
from cz_control.gui.runtime import DeviceEvent, GeneratorReviewRequired
from cz_control.gui.udc_runtime import UdcGeneratorRuntime

COOLING = (1, 519, 50)


class Plant(SimulatedTruHeatGenerator):
    """Counts commands. While ``water_ok`` is False every reset leaves the fault."""
    manual_resets = cooling_resets = starts = 0
    water_ok = True

    def trip(self, fault=COOLING):
        self.fault = fault
        self.operating_state = OperatingState.OFF

    def reset_cooling_fault(self, *, before_write):
        self.cooling_resets += 1
        if self.water_ok:
            super().reset_cooling_fault(before_write=before_write)
        else:
            before_write()

    def reset_fault(self, *, before_write):
        self.manual_resets += 1
        if self.water_ok:
            super().reset_fault(before_write=before_write)
        else:
            before_write()

    def enable_output(self, **kwargs):
        self.starts += 1
        super().enable_output(**kwargs)


def station():
    g = Plant(regulation_mode=RegulationMode.UDC)
    clock = SimpleNamespace(now=0.0)
    runtime = UdcGeneratorRuntime(g, maximum_power=100, maximum_voltage=100, monotonic=lambda: clock.now)
    return g, clock, runtime


def run(clock, runtime, start, stop):
    for clock.now in range(start, stop):
        sample = runtime.poll()
    return sample


def gave_up():
    """Output was ramping, water was closed, and all 15 automatic resets failed."""
    g, clock, runtime = station()
    runtime.enable_output()
    runtime.start_ramp(10, 3600)
    run(clock, runtime, 1, 9)
    g.water_ok = False
    g.trip()
    sample = run(clock, runtime, 9, 60)
    assert g.cooling_resets == 15 and "Check the cooling water" in sample.output_interlock
    return g, clock, runtime


def test_manual_reset_after_giving_up_can_be_repeated_until_water_is_back():
    g, clock, runtime = gave_up()
    for attempt in (1, 2, 3):                                   # water still closed
        with pytest.raises(ValueError, match="still reports 1 fault"):
            runtime.reset_fault()
        assert g.manual_resets == attempt
    sample = run(clock, runtime, 60, 70)
    assert g.cooling_resets == 15 and g.starts == 1 and sample.fault_number == 50   # nothing automatic resumed
    g.water_ok = True
    seen = []
    runtime.on_command_sample = seen.append
    message = runtime.reset_fault()
    assert "cleared" in message and "Enable output" in message
    assert g.manual_resets == 4 and len(seen) == 1
    assert not seen[0].fault_count and seen[0].operating_state is OperatingState.OFF
    assert seen[0].setpoint_percent == 0 and seen[0].cooling_review_pending
    sample = run(clock, runtime, 70, 80)
    assert g.starts == 1 and sample.operating_state is OperatingState.OFF     # no automatic ON afterwards
    runtime.enable_output()                                      # the operator's own next step
    sample = run(clock, runtime, 80, 83)
    assert sample.operating_state is OperatingState.ON and not sample.output_interlock
    g.trip()                                                     # and a later false alarm is handled again
    sample = run(clock, runtime, 83, 86)
    assert sample.operating_state is OperatingState.ON and sample.recovery_count == 1


@pytest.mark.parametrize("fault", [(1, 519, 51), (2, 519, 50), (1, 500, 12)])
def test_manual_reset_clears_faults_that_are_never_reset_automatically(fault):
    g, clock, runtime = station()
    runtime.enable_output()
    runtime.start_ramp(10, 3600)
    run(clock, runtime, 1, 9)
    g.trip(fault)
    sample = run(clock, runtime, 9, 20)
    assert g.cooling_resets == 0 and "manual review" in sample.output_interlock
    assert "cleared" in runtime.reset_fault()
    sample = run(clock, runtime, 20, 25)
    assert g.manual_resets == 1 and not sample.fault_count and g.starts == 1
    assert sample.operating_state is OperatingState.OFF and sample.setpoint_percent == 0


def test_manual_reset_is_refused_while_output_is_on_and_sends_nothing_without_a_fault():
    g, clock, runtime = station()
    assert "Nothing was sent" in runtime.reset_fault() and g.manual_resets == 0
    runtime.enable_output()
    run(clock, runtime, 1, 4)
    g.fault = (1, 500, 12)                                       # a fault reported with output still ON
    with pytest.raises(ValueError, match="Output is ON"):
        runtime.reset_fault()
    assert g.manual_resets == 0 and g.operating_state is OperatingState.ON


def test_manual_reset_needs_unlocked_controls():
    g = Plant(regulation_mode=RegulationMode.UDC)
    g.settings = SimpleNamespace(writes_enabled=False, output_changes_enabled=False)
    runtime = UdcGeneratorRuntime(g, maximum_power=100, maximum_voltage=50)
    g.trip()
    with pytest.raises(ValueError, match="locked"):
        runtime.reset_fault()
    assert g.manual_resets == 0


def test_expired_confirmation_stops_the_reset_before_it_is_sent():
    g, clock, runtime = gave_up()
    def expired():
        raise GeneratorReviewRequired("Reset confirmation expired or the fault changed. Choose Reset again.")
    sent = []
    g.reset_fault = lambda *, before_write: (before_write(), sent.append(1))
    with pytest.raises(GeneratorReviewRequired):
        runtime.reset_fault(check_confirmation=expired)
    assert not sent


@pytest.mark.parametrize("decision", ["confirm", "cancel", "no fault", "output on", "stale", "changed"])
def test_menu_command_confirms_one_reset_for_the_fault_shown(monkeypatch, decision):
    g, clock, runtime = station()
    backend = SessionBackend(simulation=True, temporary=True)
    app = SimpleNamespace(events=backend, workers={"generator": object()}, writable_devices={"generator"},
                          _closing=False, _switching_session=False, _translation_interlock=False,
                          _growth_locked=False, simulation=False, controls_enabled=True)
    actions, prompts, notices = [], [], []
    app._submit = lambda device, label, action, **kw: actions.append((label, action))

    def publish(fault, **changes):
        g.fault = fault
        event = DeviceEvent.now("generator", "reading", replace(runtime.poll(), **changes))
        backend.put(event)
        return event

    def confirm(title, text, **kwargs):
        assert kwargs["default"] == "no" and "ALL pending faults" in text and "51951" in text
        prompts.append(title)
        if decision == "changed":
            publish((2, 519, 51))
        return decision != "cancel"

    monkeypatch.setattr(gui.messagebox, "askyesno", confirm)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda title, text, **kw: notices.append(text))
    try:
        if decision == "no fault":
            publish((0, 500, 0))
        elif decision == "output on":
            publish((1, 519, 51), operating_state=OperatingState.ON)
        else:
            event = publish((1, 519, 51))
            if decision == "stale":
                backend.put(replace(event, monotonic_s=event.monotonic_s - 10))
        gui.ControlDashboard._reset_generator_fault(app)
        assert len(actions) == int(decision == "confirm")
        assert len(prompts) == int(decision in {"confirm", "cancel", "changed"})
        assert bool(notices) == (decision not in {"confirm", "cancel"})
        if actions:
            label, action = actions[0]
            assert label == "reset fault" and "cleared" in action(runtime)
            assert g.manual_resets == 1 and g.starts == 0
            assert g.commanded_raw_values[-1:] in ([], [0])          # only ever a zero request
    finally:
        backend.close()
