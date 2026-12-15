from decimal import Decimal

import pytest

from cz_control.devices.translation import (
    MotionProfile,
    microsteps_to_mm,
    mm_per_hour_to_microsteps_per_second,
    mm_per_min_to_microsteps_per_second,
    mm_to_microsteps,
    quantize_position_mm,
)


def test_confirmed_position_conversion() -> None:
    assert mm_to_microsteps(1) == 512_000
    assert microsteps_to_mm(512_000) == Decimal("1")


def test_confirmed_fast_velocity_conversion() -> None:
    assert mm_per_min_to_microsteps_per_second(120) == 1_024_000
    assert mm_per_min_to_microsteps_per_second(10) == 85_333


def test_confirmed_growth_velocity_conversion() -> None:
    assert mm_per_hour_to_microsteps_per_second("0.1") == 14
    assert mm_per_hour_to_microsteps_per_second(1) == 142


def test_profiles_reject_excess_speed() -> None:
    with pytest.raises(ValueError):
        MotionProfile.GROWTH.to_microsteps_per_second("1.01")
    with pytest.raises(ValueError):
        MotionProfile.SETUP.to_microsteps_per_second("120.1")


def test_position_quantization_is_explicit() -> None:
    command = quantize_position_mm("0.000001")
    assert command.microsteps == 1
    assert command.actual_mm == Decimal(1) / 512_000
    assert command.error_mm == command.actual_mm - Decimal("0.000001")


def test_setup_speed_quantization_is_explicit() -> None:
    command = MotionProfile.SETUP.quantize_speed(100)
    assert command.microsteps_per_second == 853_333
    assert command.actual == Decimal("99.9999609375")
