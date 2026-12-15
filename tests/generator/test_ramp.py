from __future__ import annotations

from decimal import Decimal

import pytest

from cz_control.devices.generator import (
    GeneratorSafetyError,
    OperatingState,
    RegulationMode,
    SimulatedTruHeatGenerator,
    ramp_power_setpoint,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_bidirectional_ramp_reaches_quantized_target() -> None:
    clock = FakeClock()
    generator = SimulatedTruHeatGenerator(
        setpoint_scale=1000,
        initial_percent=0,
        max_power_percent=10,
    )

    upward = ramp_power_setpoint(
        generator,
        1,
        3600,
        update_interval_seconds=0.25,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )
    downward = ramp_power_setpoint(
        generator,
        Decimal("0.5"),
        3600,
        update_interval_seconds=0.25,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert upward.percent == Decimal("1")
    assert downward.percent == Decimal("0.5")
    assert generator.commanded_raw_values[-1] == 5


def test_target_limit_checked_before_any_ramp_write() -> None:
    clock = FakeClock()
    generator = SimulatedTruHeatGenerator(max_power_percent=5)

    with pytest.raises(GeneratorSafetyError):
        ramp_power_setpoint(
            generator,
            6,
            100,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

    assert generator.commanded_raw_values == []


def test_simulated_mode_change_requires_off_and_zero_setpoint() -> None:
    running = SimulatedTruHeatGenerator(
        regulation_mode=RegulationMode.UDC,
        operating_state=OperatingState.ON,
    )
    with pytest.raises(GeneratorSafetyError, match="reports OFF"):
        running.set_regulation_mode(RegulationMode.PDC)

    nonzero = SimulatedTruHeatGenerator(
        regulation_mode=RegulationMode.UDC,
        initial_percent=1,
    )
    with pytest.raises(GeneratorSafetyError, match="exactly zero"):
        nonzero.set_regulation_mode(RegulationMode.PDC)

    safe = SimulatedTruHeatGenerator(regulation_mode=RegulationMode.UDC)
    assert safe.set_regulation_mode(RegulationMode.PDC) is RegulationMode.PDC
