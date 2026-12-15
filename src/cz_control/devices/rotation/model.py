"""Data returned by the rotation controller."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True, slots=True)
class ControllerVersion:
    software: int
    hardware: int
    application_number: int
    application_version: int

    def __str__(self) -> str:
        return (
            f"software=0x{self.software:04X}, hardware=0x{self.hardware:04X}, "
            f"application=0x{self.application_number:04X}/"
            f"0x{self.application_version:04X}"
        )


@dataclass(frozen=True, slots=True)
class VelocityReading:
    actual_rpm: int
    requested_rpm: int
    received_at: datetime

    @classmethod
    def now(cls, actual_rpm: int, requested_rpm: int) -> VelocityReading:
        return cls(actual_rpm, requested_rpm, datetime.now(timezone.utc))


@dataclass(frozen=True, slots=True)
class ControllerStatus:
    raw: int

    @property
    def has_error(self) -> bool:
        return bool(self.raw & (1 << 9))

    @property
    def software_enabled(self) -> bool:
        return bool(self.raw & (1 << 10))

    @property
    def power_stage_enabled(self) -> bool:
        return ((self.raw >> 14) & 0b11) in (0b10, 0b11)


ERROR_BITS: dict[int, str] = {
    0: "Hall sensor error",
    1: "encoder index processing error",
    2: "wrong encoder resolution",
    3: "Hall sensor 3 not found",
    4: "over-current",
    5: "over-voltage",
    6: "over-speed",
    7: "supply voltage too low",
    8: "angle detection error",
    11: "over-temperature",
    13: "parameter out of range",
}


def describe_errors(raw: int) -> tuple[str, ...]:
    return tuple(label for bit, label in ERROR_BITS.items() if raw & (1 << bit))
