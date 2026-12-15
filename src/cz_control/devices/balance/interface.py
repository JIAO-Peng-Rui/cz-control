"""Interface shared by physical and simulated balances."""

from __future__ import annotations

from typing import Protocol

from .model import TareResult, WeightReading


class Balance(Protocol):
    def identify(self) -> str:
        """Return the instrument identification response."""

    def read_stable(self) -> WeightReading:
        """Wait for and return a stable weight reading."""

    def read_immediate(self) -> WeightReading:
        """Return the most recent weight, whether stable or dynamic."""

    def tare(self) -> TareResult:
        """Store the next stable gross weight as the new tare."""

    def close(self) -> None:
        """Release resources held by the balance."""
