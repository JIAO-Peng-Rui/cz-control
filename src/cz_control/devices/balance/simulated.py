"""Deterministic balance simulator for development and tests."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from .model import Stability, TareResult, WeightReading


class SimulatedBalance:
    def __init__(self, value: Decimal | str = "0", unit: str = "g") -> None:
        self._gross_value = Decimal(value)
        self._tare_value = Decimal("0")
        self._unit = unit
        self._stability = Stability.STABLE

    def identify(self) -> str:
        return 'I2 A "SIMULATED" "XPE3003SD5"'

    def set_weight(
        self,
        value: Decimal | str,
        *,
        stable: bool = True,
    ) -> None:
        self._gross_value = Decimal(value)
        self._stability = Stability.STABLE if stable else Stability.DYNAMIC

    def read_stable(self) -> WeightReading:
        return self._reading(Stability.STABLE)

    def read_immediate(self) -> WeightReading:
        return self._reading(self._stability)

    def tare(self) -> TareResult:
        self._tare_value = self._gross_value
        return TareResult(
            tare_value=self._tare_value,
            unit=self._unit,
            completed_at=datetime.now(timezone.utc),
            raw_response=f"T S {self._tare_value} {self._unit}",
        )

    def close(self) -> None:
        pass

    def _reading(self, stability: Stability) -> WeightReading:
        status = "S" if stability is Stability.STABLE else "D"
        net_value = self._gross_value - self._tare_value
        raw = f"S {status} {net_value} {self._unit}"
        return WeightReading(
            value=net_value,
            unit=self._unit,
            stability=stability,
            received_at=datetime.now(timezone.utc),
            raw_response=raw,
        )
