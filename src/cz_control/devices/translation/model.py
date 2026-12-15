"""Engineering-unit conversions and immutable translation-axis readings."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum


MICROSTEPS_PER_MOTOR_REVOLUTION = 51_200
MOTOR_REVOLUTIONS_PER_MM = 10
MICROSTEPS_PER_MM = MICROSTEPS_PER_MOTOR_REVOLUTION * MOTOR_REVOLUTIONS_PER_MM


def _decimal(value: Decimal | float | int | str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def mm_to_microsteps(mm: Decimal | float | int | str) -> int:
    """Convert vertical millimetres to the nearest controller microstep."""
    return int(
        (_decimal(mm) * MICROSTEPS_PER_MM).to_integral_value(rounding=ROUND_HALF_UP)
    )


def microsteps_to_mm(microsteps: int) -> Decimal:
    return Decimal(microsteps) / MICROSTEPS_PER_MM


def mm_per_min_to_microsteps_per_second(
    speed: Decimal | float | int | str,
) -> int:
    return int(
        (_decimal(speed) * MICROSTEPS_PER_MM / 60).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )


def mm_per_hour_to_microsteps_per_second(
    speed: Decimal | float | int | str,
) -> int:
    return int(
        (_decimal(speed) * MICROSTEPS_PER_MM / 3600).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )


def microsteps_per_second_to_mm_per_min(value: int) -> Decimal:
    return Decimal(value) * 60 / MICROSTEPS_PER_MM


@dataclass(frozen=True, slots=True)
class QuantizedPosition:
    requested_mm: Decimal
    microsteps: int
    actual_mm: Decimal

    @property
    def error_mm(self) -> Decimal:
        return self.actual_mm - self.requested_mm


@dataclass(frozen=True, slots=True)
class QuantizedSpeed:
    requested: Decimal
    unit: str
    microsteps_per_second: int
    actual: Decimal

    @property
    def error(self) -> Decimal:
        return self.actual - self.requested


@dataclass(frozen=True, slots=True)
class ReferenceUpdate:
    previous_position_mm: Decimal
    new_reference_mm: Decimal
    minimum_position_mm: Decimal | None
    maximum_position_mm: Decimal | None


class MotionProfile(str, Enum):
    GROWTH = "growth"
    SETUP = "setup"

    @property
    def unit(self) -> str:
        return "mm/h" if self is MotionProfile.GROWTH else "mm/min"

    @property
    def maximum_speed(self) -> Decimal:
        return Decimal("1") if self is MotionProfile.GROWTH else Decimal("120")

    def to_microsteps_per_second(self, speed: Decimal | float | int | str) -> int:
        value = _decimal(speed)
        if value < 0:
            raise ValueError("profile speed magnitude cannot be negative")
        if value > self.maximum_speed:
            raise ValueError(
                f"{value} {self.unit} exceeds the {self.value} limit of "
                f"{self.maximum_speed} {self.unit}"
            )
        if self is MotionProfile.GROWTH:
            return mm_per_hour_to_microsteps_per_second(value)
        return mm_per_min_to_microsteps_per_second(value)

    def quantize_speed(
        self, speed: Decimal | float | int | str
    ) -> QuantizedSpeed:
        requested = _decimal(speed)
        microsteps_per_second = self.to_microsteps_per_second(requested)
        actual_mm_per_min = microsteps_per_second_to_mm_per_min(
            microsteps_per_second
        )
        actual = (
            actual_mm_per_min * 60
            if self is MotionProfile.GROWTH
            else actual_mm_per_min
        )
        return QuantizedSpeed(
            requested, self.unit, microsteps_per_second, actual
        )


def quantize_position_mm(
    mm: Decimal | float | int | str,
) -> QuantizedPosition:
    requested = _decimal(mm)
    microsteps = mm_to_microsteps(requested)
    return QuantizedPosition(
        requested, microsteps, microsteps_to_mm(microsteps)
    )


@dataclass(frozen=True, slots=True)
class PositionReading:
    microsteps: int
    mm: Decimal
    received_at: datetime

    @classmethod
    def now(cls, microsteps: int) -> "PositionReading":
        return cls(microsteps, microsteps_to_mm(microsteps), datetime.now(timezone.utc))


@dataclass(frozen=True, slots=True)
class VelocityReading:
    microsteps_per_second: int
    mm_per_min: Decimal
    received_at: datetime

    @property
    def mm_per_hour(self) -> Decimal:
        return self.mm_per_min * 60

    @classmethod
    def now(cls, microsteps_per_second: int) -> "VelocityReading":
        return cls(
            microsteps_per_second,
            microsteps_per_second_to_mm_per_min(microsteps_per_second),
            datetime.now(timezone.utc),
        )


@dataclass(frozen=True, slots=True)
class TranslationConfiguration:
    microstep_resolution: int
    encoder_enabled: bool

    @property
    def microsteps_per_revolution(self) -> int:
        return 200 * self.microstep_resolution


ERROR_DESCRIPTIONS: dict[int, str] = {
    0: "no error",
    22: "initial velocity VI must be lower than maximum velocity VM",
    83: "positive travel limit active",
    84: "negative travel limit active",
    86: "motor stall detected",
}


def describe_error(code: int) -> str:
    return ERROR_DESCRIPTIONS.get(code, "controller error; consult the MCode manual")
