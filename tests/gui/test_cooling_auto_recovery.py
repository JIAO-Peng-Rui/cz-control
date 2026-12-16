"""Automatic reset and restart for fault 519/50 ("51950"), approved 2026-12-15.

Simulated generator only. The supervised, operator-reviewed reset is covered in
test_cooling_trip.py with automatic recovery switched off.
"""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import OperatingState, RegulationMode, SimulatedTruHeatGenerator
from cz_control.gui.backend import SessionBackend
from cz_control.gui.runtime import DeviceWorker
from cz_control.gui.udc_runtime import UdcGeneratorRuntime

COOLING = (1, 519, 50)


class Plant(SimulatedTruHeatGenerator):
    """Counts resets and ON/OFF transitions; a trip drops output like the device."""
    resets = starts = stops = 0
    reset_clears = True
    clock = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reset_times = []

    def trip(self, fault=COOLING):
        self.fault = fault
        self.operating_state = OperatingState.OFF

    def reset_cooling_fault(self, *, before_write):
        self.resets += 1
        if self.clock is not None:
            self.reset_times.append(self.clock.now)
        if self.reset_clears:
            super().reset_cooling_fault(before_write=before_write)
        else:
            before_write()

    def enable_output(self, **kwargs):
        self.starts += 1
        super().enable_output(**kwargs)

    def disable_output(self):
        self.stops += 1
        super().disable_output()


def plant(**kwargs):
    g = Plant(regulation_mode=RegulationMode.UDC)
    clock = g.clock = SimpleNamespace(now=0.0)
    runtime = UdcGeneratorRuntime(g, maximum_power=100, maximum_voltage=100,
                                  monotonic=lambda: clock.now, **kwargs)
    return g, clock, runtime


def run(clock, runtime, start, stop):
    for clock.now in range(start, stop):
        sample = runtime.poll()
    return sample


def ramping(**kwargs):
    g, clock, runtime = plant(**kwargs)
    runtime.enable_output()
    runtime.start_ramp(10, 3600)
    before = run(clock, runtime, 1, 9)
    assert before.ramp_active and before.working_power_percent > 5
    return g, clock, runtime, before


def test_51950_is_reset_and_the_previous_request_is_back_in_the_same_poll():
    g, clock, runtime, before = ramping()
    assert before.setpoint_percent > 5 and before.calculated_power_percent > 0
    g.trip()
    clock.now = 9
    sample = runtime.poll()
    assert g.resets == 1 and g.starts == 2
    assert not sample.fault_count and not sample.fault_number and not sample.output_interlock
    assert not sample.cooling_review_required
    assert sample.operating_state is OperatingState.ON and sample.switching_on
    assert sample.recovery_count == 1 and "519/50" in sample.recovery_note
    # Power and voltage requests are back at once, not climbing from zero.
    assert sample.setpoint_percent == before.setpoint_percent
    assert sample.working_power_percent == before.working_power_percent
    assert sample.calculated_power_percent >= before.calculated_power_percent
    assert "written back" in sample.recovery_note and "in one step" in sample.recovery_note
    assert sample.ramp_active and sample.ramp_target_percent == 10
    # One zero write for the guarded enable, then the old request in a single write.
    assert g.commanded_raw_values[-2:] == [0, g.scale.percent_to_raw(before.setpoint_percent)]
    for clock.now in range(10, 260):
        sample = runtime.poll()
    assert not sample.ramp_active and sample.working_power_percent == 10
    assert abs(sample.calculated_power_percent - 10) < D(".03")
    assert not sample.output_interlock and g.operating_state is OperatingState.ON


def test_restored_voltage_request_never_exceeds_the_voltage_ceiling():
    g, clock, runtime, before = ramping()
    runtime.maximum_voltage = D(4)             # ceiling lowered below the earlier request
    g.trip()
    clock.now = 9
    sample = runtime.poll()
    assert sample.operating_state is OperatingState.ON
    assert sample.setpoint_percent <= 4 < before.setpoint_percent


def test_failed_voltage_write_back_leaves_output_on_and_feedback_raises_it():
    g, clock, runtime, before = ramping()
    write = g.set_voltage_setpoint_percent
    def refuse_nonzero(percent, **kwargs):
        if D(str(percent)) > 0 and "refused" not in seen:
            seen.append("refused")
            raise ValueError("write refused")
        return write(percent, **kwargs)
    seen = []
    g.set_voltage_setpoint_percent = refuse_nonzero
    g.trip()
    clock.now = 9
    sample = runtime.poll()
    assert sample.operating_state is OperatingState.ON and sample.recovery_count == 1
    assert "not written back" in sample.recovery_note and sample.setpoint_percent == 0
    sample = run(clock, runtime, 10, 40)
    assert sample.setpoint_percent > 5 and sample.ramp_target_percent == 10


def test_trip_is_still_recorded_once_when_recovery_succeeds(tmp_path):
    g, clock, runtime = plant()
    session = SessionBackend(tmp_path, temporary=False, monotonic=lambda: clock.now)
    worker = DeviceWorker("generator", runtime, lambda r: r.poll(), session, interval_seconds=1)
    session.start()
    try:
        runtime.enable_output()
        runtime.start_ramp(4, 3600)
        clock.now = 1
        worker._publish_reading(runtime.poll())
        g.trip()
        clock.now = 2
        recovered = runtime.poll()
        trip = session.device_state("generator")
        assert trip.kind == "cooling_trip" and trip.payload["working_percent"] is not None
        assert recovered.recovery_count == 1 and runtime.cooling_trip_id == 1
        g.trip()                                  # a second, separate episode
        clock.now = 3
        assert runtime.poll().recovery_count == 2 and runtime.cooling_trip_id == 2
    finally:
        session.close()


def test_real_water_fault_stops_after_15_resets_two_seconds_apart():
    """The generator keeps 51950 while flow is low: every reset fails, then we stop."""
    g, clock, runtime, _ = ramping()
    g.reset_clears = False
    g.trip()
    sample = run(clock, runtime, 9, 37)
    assert "automatic reset and restart in progress (attempt 14 of 15" in sample.output_interlock
    sample = run(clock, runtime, 37, 120)
    assert g.reset_times == list(range(9, 39, 2)) and g.resets == 15      # 9, 11, ... 37
    assert g.starts == 1 and sample.operating_state is OperatingState.OFF
    assert sample.setpoint_percent == 0 and not sample.ramp_active and sample.recovery_count == 0
    assert "not cleared by 15 automatic attempts" in sample.output_interlock
    assert "Check the cooling water" in sample.output_interlock and "manual review" in sample.output_interlock
    assert "Automatic recovery stopped" in sample.recovery_note
    with pytest.raises(ValueError):
        runtime.start_ramp(5, 10)
    # Water restored and the fault cleared at the panel: still no automatic restart.
    g.fault = (0, 500, 0)
    sample = run(clock, runtime, 120, 140)
    assert g.resets == 15 and g.starts == 1 and sample.operating_state is OperatingState.OFF
    assert sample.output_interlock
    # After the operator enables again, a new false alarm is handled as usual.
    runtime.enable_output()
    run(clock, runtime, 140, 143)
    g.reset_clears = True
    g.trip()
    sample = run(clock, runtime, 143, 146)
    assert sample.operating_state is OperatingState.ON and sample.recovery_count == 1 and g.resets == 16


def test_output_off_after_giving_up_sends_no_further_resets():
    g, clock, runtime, _ = ramping()
    g.reset_clears = False
    g.trip()
    run(clock, runtime, 9, 60)
    runtime.disable_output()
    run(clock, runtime, 60, 120)
    assert g.resets == 15 and g.starts == 1


def test_reset_that_succeeds_on_a_later_attempt_stops_retrying_and_restores_the_ramp():
    g, clock, runtime, before = ramping()
    g.reset_clears = False
    g.trip()
    run(clock, runtime, 9, 16)                 # attempts at 9, 11, 13 and 15 fail
    g.reset_clears = True                      # flow is back: the next reset clears
    sample = run(clock, runtime, 16, 30)
    assert g.reset_times == [9, 11, 13, 15, 17] and g.starts == 2
    assert sample.operating_state is OperatingState.ON and not sample.output_interlock
    assert sample.recovery_count == 1 and "attempt 5 of 15" in sample.recovery_note
    assert sample.ramp_target_percent == 10 and sample.working_power_percent >= before.working_power_percent


def test_fault_cleared_but_enable_refused_is_reported_as_such_not_as_water():
    g, clock, runtime, _ = ramping()
    def refuse(**_kwargs):
        g.starts += 1
        raise ValueError("Generator did not accept ON")
    g.enable_output = refuse
    g.trip()
    sample = run(clock, runtime, 9, 60)
    assert g.resets == 1 and g.starts == 1 + 15            # one reset cleared it; ON refused 15 times
    assert "cleared, but output could not be re-enabled" in sample.output_interlock
    assert "cooling water" not in sample.output_interlock
    assert sample.operating_state is OperatingState.OFF


def test_resets_with_output_off_also_stop_after_15():
    g, clock, runtime = plant()
    g.reset_clears = False
    g.trip()
    sample = run(clock, runtime, 1, 80)
    assert g.resets == 15 and g.starts == 0 and sample.fault_number == 50
    assert g.reset_times == list(range(1, 31, 2))


def test_output_enabled_at_zero_without_a_ramp_is_restarted_at_zero():
    g, clock, runtime = plant()
    runtime.enable_output()
    run(clock, runtime, 1, 4)
    g.trip()
    sample = run(clock, runtime, 4, 8)
    assert sample.operating_state is OperatingState.ON and sample.setpoint_percent == 0
    assert sample.recovery_count == 1 and sample.ramp_target_percent is None


@pytest.mark.parametrize("fault", [(1, 519, 51), (2, 519, 50), (0, 519, 50), (1, 500, 50)])
def test_other_or_multiple_faults_still_latch_for_manual_review(fault):
    g, clock, runtime, _ = ramping()
    g.trip(fault)
    sample = run(clock, runtime, 9, 30)
    assert g.resets == 0 and g.starts == 1 and sample.recovery_count == 0
    assert "manual review" in sample.output_interlock
    assert sample.operating_state is OperatingState.OFF
    g.fault = (0, 500, 0)
    assert run(clock, runtime, 30, 40).output_interlock     # clearing alone never restarts
    assert g.starts == 1


def test_second_fault_during_recovery_ends_it():
    g, clock, runtime, _ = ramping()
    g.reset_clears = False
    g.trip()
    run(clock, runtime, 9, 12)
    g.fault = (2, 519, 50)
    sample = run(clock, runtime, 12, 40)
    assert "manual review" in sample.output_interlock and g.resets == 2 and g.starts == 1
    assert sample.operating_state is OperatingState.OFF
    g.fault = COOLING                                         # back to a single 51950: still manual
    g.reset_clears = True
    sample = run(clock, runtime, 40, 60)
    assert g.starts == 1 and sample.operating_state is OperatingState.OFF


def test_output_off_cancels_a_pending_recovery():
    g, clock, runtime, _ = ramping()
    g.reset_clears = False
    g.trip()
    run(clock, runtime, 9, 11)
    runtime.disable_output()
    g.reset_clears = True
    sample = run(clock, runtime, 11, 40)
    assert sample.operating_state is OperatingState.OFF and not sample.ramp_active
    assert g.starts == 1 and not sample.fault_number          # code reset, output stays OFF


def test_51950_while_output_is_off_is_reset_without_switching_on():
    g, clock, runtime = plant()
    g.trip()
    sample = run(clock, runtime, 1, 6)
    assert g.resets == 1 and g.starts == 0 and not sample.fault_number
    assert sample.operating_state is OperatingState.OFF and sample.recovery_count == 1
    assert sample.cooling_review_required                      # Enable stays an operator action


def test_stop_seen_one_poll_before_the_fault_code_is_still_recovered():
    g, clock, runtime, before = ramping()
    g.operating_state = OperatingState.OFF
    clock.now = 9
    assert "stopped unexpectedly" in runtime.poll().output_interlock
    g.fault = COOLING
    clock.now = 10
    sample = runtime.poll()
    assert sample.operating_state is OperatingState.ON and not sample.output_interlock
    assert sample.working_power_percent == before.working_power_percent
    assert sample.ramp_target_percent == 10
    assert sample.setpoint_percent == before.setpoint_percent


def test_unexpected_stop_without_the_fault_code_is_not_restarted():
    g, clock, runtime, _ = ramping()
    g.operating_state = OperatingState.OFF
    sample = run(clock, runtime, 9, 40)
    assert sample.output_interlock and sample.operating_state is OperatingState.OFF
    assert g.resets == 0 and g.starts == 1


def test_51950_long_after_an_unrelated_stop_does_not_restart():
    g, clock, runtime, _ = ramping()
    g.operating_state = OperatingState.OFF
    run(clock, runtime, 9, 40)
    g.fault = COOLING
    sample = run(clock, runtime, 40, 50)
    assert g.starts == 1 and sample.operating_state is OperatingState.OFF


def test_readonly_session_never_resets_or_restarts():
    g = Plant(regulation_mode=RegulationMode.UDC, operating_state=OperatingState.ON, initial_percent=20)
    g.settings = SimpleNamespace(writes_enabled=False, output_changes_enabled=False)
    clock = SimpleNamespace(now=0.0)
    runtime = UdcGeneratorRuntime(g, maximum_power=100, maximum_voltage=50, monotonic=lambda: clock.now)
    g.fault = COOLING
    sample = run(clock, runtime, 1, 20)
    assert g.resets == g.starts == g.stops == 0 and sample.fault_number == 50


def test_empty_fault_list_switches_automatic_recovery_off():
    g, clock, runtime, _ = ramping(auto_recovery_faults=())
    g.trip()
    sample = run(clock, runtime, 9, 30)
    assert g.resets == 0 and g.starts == 1 and "manual review" in sample.output_interlock


def test_generator_card_shows_progress_and_logs_each_recovery_once():
    from cz_control.gui.app import ControlDashboard

    g, clock, runtime, _ = ramping()
    notes, logs = [], []
    field = SimpleNamespace(set=lambda value: None)
    app = SimpleNamespace(started_at=0, events=SessionBackend(simulation=True, temporary=True),
        connection_settings=SimpleNamespace(load_warning_percent=30),
        generator_actual_metric=field, generator_target_metric=field, generator_setpoint_metric=field,
        generator_detail=field, generator_safety_note=SimpleNamespace(set=notes.append),
        _redraw_process_chart=lambda: None, _set_status=lambda dev, text, color: None,
        _log=lambda msg, **kw: logs.append(msg))
    try:
        g.reset_clears = False
        g.trip()
        for clock.now in range(9, 12):
            ControlDashboard._display_reading(app, "generator", runtime.poll())
        assert "automatic reset and restart in progress" in notes[-1] and "Output OFF" in notes[-1]
        g.reset_clears = True
        for clock.now in range(12, 30):
            ControlDashboard._display_reading(app, "generator", runtime.poll())
        done = [line for line in logs if "restarted automatically" in line]
        assert len(done) == 1 and "Automatic resets this session: 1." in done[0]
    finally:
        runtime.shutdown()
        app.events.close()
