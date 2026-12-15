from decimal import Decimal
from queue import Queue

import pytest

from cz_control.devices.generator import SimulatedTruHeatGenerator
from cz_control.gui.app import AxisRangeTracker
from cz_control.gui.runtime import (
    DeviceEvent,
    DeviceWorker,
    GeneratorRuntime,
    TimeSeries,
    set_rotation_speed_and_readback,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_generator_runtime_advances_ramp_during_polling() -> None:
    clock = Clock()
    generator = SimulatedTruHeatGenerator(max_power_percent=Decimal("2"))
    runtime = GeneratorRuntime(generator, monotonic=clock)

    runtime.start_ramp(Decimal("1"), Decimal("3600"))
    clock.now = 0.5
    halfway = runtime.poll()
    clock.now = 1.1
    complete = runtime.poll()

    assert halfway.ramp_active is True
    assert halfway.setpoint_percent == pytest.approx(Decimal("0.5"), abs=Decimal("0.03"))
    assert complete.ramp_active is False
    assert complete.setpoint_percent == pytest.approx(
        Decimal("1"), abs=Decimal("0.03")
    )


def test_cancel_ramp_holds_current_setpoint() -> None:
    clock = Clock()
    generator = SimulatedTruHeatGenerator(max_power_percent=Decimal("2"))
    runtime = GeneratorRuntime(generator, monotonic=clock)
    runtime.start_ramp("1", "3600")
    clock.now = 0.25
    before_hold = runtime.poll().setpoint_percent

    runtime.cancel_ramp()
    clock.now = 10
    after_hold = runtime.poll()

    assert after_hold.ramp_active is False
    assert after_hold.setpoint_percent == before_hold


def test_time_series_is_bounded() -> None:
    series = TimeSeries(maximum_points=3)
    for value in range(5):
        series.append(value, value * 2)

    assert series.points() == ((2.0, 4.0), (3.0, 6.0), (4.0, 8.0))


def test_worker_runs_shutdown_action_before_close() -> None:
    calls: list[str] = []

    class Device:
        def close(self) -> None:
            calls.append("close")

    worker = DeviceWorker(
        "test",
        Device(),
        lambda _device: "reading",
        Queue[DeviceEvent](),
        interval_seconds=1,
        shutdown=lambda _device: calls.append("shutdown"),
    )
    worker.start()
    worker.stop()

    assert calls == ["shutdown", "close"]


def test_rotation_command_uses_zero_enable_target_then_reads_back() -> None:
    calls: list[tuple[str, int | None]] = []

    class Motor:
        def set_speed_rpm(self, rpm: int) -> None:
            calls.append(("set", rpm))

        def enable(self) -> None:
            calls.append(("enable", None))

        def read_velocity(self, *, realtime: bool = False):
            calls.append(("read_velocity", None))
            assert realtime is False

            class Reading:
                actual_rpm = 9
                requested_rpm = 10

            return Reading()

        def read_status(self):
            calls.append(("read_status", None))

            class Status:
                software_enabled = True
                power_stage_enabled = True

            return Status()

        def read_errors(self) -> int:
            calls.append(("read_errors", None))
            return 0

    snapshot = set_rotation_speed_and_readback(Motor(), 10)

    assert calls == [
        ("set", 0),
        ("enable", None),
        ("set", 10),
        ("read_velocity", None),
        ("read_status", None),
        ("read_errors", None),
    ]
    assert snapshot.actual_rpm == 9
    assert snapshot.requested_rpm == 10
    assert snapshot.enabled is True


def test_plot_range_expands_immediately_and_contracts_gradually() -> None:
    tracker = AxisRangeTracker(1.0, nonnegative=True)
    initial = tracker.update([0.0])
    expanded = tracker.update([0.0, 10.0])
    contracted_once = tracker.update([5.0, 5.1])

    assert initial[0] == 0
    assert expanded[1] >= 10
    assert contracted_once[1] < expanded[1]
    assert contracted_once[1] > 5.6
