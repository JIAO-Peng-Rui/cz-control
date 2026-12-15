"""Values and status returned by a TRUMPF TruHeat MF generator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from enum import IntEnum


class RegulationMode(IntEnum):
    UDC = 0
    IDC = 1
    PDC = 2


class OperatingState(IntEnum):
    OFF = 0
    ON = 1


class RemoteControlMode(IntEnum):
    NOT_USED = 0
    INTERNAL = 1
    ANALOG_DIGITAL = 2
    RS232 = 3
    RS485 = 4
    PROFIBUS = 5


@dataclass(frozen=True, slots=True)
class SetpointScale:
    maximum_raw: int

    def __post_init__(self) -> None:
        if self.maximum_raw not in (1000, 4095, 10000):
            raise ValueError("setpoint scale must be 1000, 4095, or 10000")

    def percent_to_raw(self, percent: Decimal | float | int | str) -> int:
        value = Decimal(str(percent))
        if not Decimal("0") <= value <= Decimal("100"):
            raise ValueError("power percentage must be between 0 and 100")
        return int(
            (value * self.maximum_raw / Decimal("100")).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )

    def raw_to_percent(self, raw: int) -> Decimal:
        if not 0 <= raw <= self.maximum_raw:
            raise ValueError(
                f"raw setpoint {raw} is outside configured scale 0..{self.maximum_raw}"
            )
        return Decimal(raw) * Decimal("100") / Decimal(self.maximum_raw)

    def quantize_percent(self, percent: Decimal | float | int | str) -> Decimal:
        return self.raw_to_percent(self.percent_to_raw(percent))


@dataclass(frozen=True, slots=True)
class PowerReading:
    percent: Decimal
    raw: int
    received_at: datetime

    @classmethod
    def now(cls, percent: Decimal, raw: int) -> PowerReading:
        return cls(percent, raw, datetime.now(timezone.utc))


@dataclass(frozen=True, slots=True)
class GeneratorStatus:
    status_1: int
    status_2: int
    received_at: datetime

    @classmethod
    def now(cls, status_1: int, status_2: int) -> GeneratorStatus:
        return cls(status_1, status_2, datetime.now(timezone.utc))

    @property
    def status_1_high(self) -> int:
        return self.status_1 >> 8

    @property
    def status_1_low(self) -> int:
        return self.status_1 & 0xFF

    @property
    def status_2_low(self) -> int:
        return self.status_2 & 0xFF

    @property
    def remote_control_code(self) -> int:
        return self.status_1_high & 0b111

    @property
    def remote_control_mode(self) -> RemoteControlMode | None:
        try:
            return RemoteControlMode(self.remote_control_code)
        except ValueError:
            return None

    @property
    def circuit_ready(self) -> bool:
        return bool(self.status_1_high & (1 << 6))

    @property
    def external_setpoint_selected(self) -> bool:
        return bool(self.status_1_high & (1 << 7))

    @property
    def active_regulator_code(self) -> int:
        return (self.status_1_low >> 5) & 0b111

    @property
    def active_regulator_mode(self) -> RegulationMode | None:
        try:
            return RegulationMode(self.active_regulator_code)
        except ValueError:
            return None

    @property
    def switching_on(self) -> bool:
        return bool(self.status_1_low & (1 << 1))

    @property
    def contactor_on(self) -> bool:
        return bool(self.status_1_low & 1)

    @property
    def has_limit_or_energy_alarm(self) -> bool:
        return bool(self.status_2_low & 0x0F)


@dataclass(frozen=True, slots=True)
class FaultSummary:
    count: int
    function_number: int
    fault_number: int
    received_at: datetime

    @classmethod
    def now(cls, count: int, function_number: int, fault_number: int) -> FaultSummary:
        return cls(count, function_number, fault_number, datetime.now(timezone.utc))
