"""Protocol shared by physical and simulated translation controllers."""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

from .model import (
    MotionProfile,
    PositionReading,
    ReferenceUpdate,
    TranslationConfiguration,
    VelocityReading,
)


class TranslationAxis(Protocol):
    def read_position(self) -> PositionReading: ...
    def read_velocity(self) -> VelocityReading: ...
    def read_error(self) -> int: ...
    def read_configuration(self) -> TranslationConfiguration: ...
    def verify_configuration(self) -> TranslationConfiguration: ...
    def set_reference_mm(
        self, value_mm: Decimal | float | int | str = 0
    ) -> ReferenceUpdate: ...
    def start_velocity(
        self,
        signed_speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> VelocityReading: ...
    def move_to_mm(
        self,
        target_mm: Decimal | float | int | str,
        speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...
