"""Typed balance measurements."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum


class Stability(str, Enum):
    STABLE = "stable"
    DYNAMIC = "dynamic"


@dataclass(frozen=True, slots=True)
class WeightReading:
    value: Decimal
    unit: str
    stability: Stability
    received_at: datetime
    raw_response: str

    @property
    def is_stable(self) -> bool:
        return self.stability is Stability.STABLE


@dataclass(frozen=True, slots=True)
class TareResult:
    tare_value: Decimal
    unit: str
    completed_at: datetime
    raw_response: str
