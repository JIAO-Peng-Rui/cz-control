"""Small in-memory translation controller for UI development and dry runs."""

from __future__ import annotations

from decimal import Decimal
import time
from typing import Callable

from .model import (
    MotionProfile,
    PositionReading,
    ReferenceUpdate,
    TranslationConfiguration,
    VelocityReading,
    microsteps_to_mm,
    mm_to_microsteps,
)


class SimulatedTranslationController:
    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic,
                 initial_position_mm: Decimal = Decimal(0)) -> None:
        self.position_steps = mm_to_microsteps(initial_position_mm)
        self.velocity_steps_s = 0
        self._clock = monotonic
        self._updated = self._clock()
        self._target_steps: int | None = None

    def _advance(self) -> None:
        now = self._clock()
        next_position = self.position_steps + round(self.velocity_steps_s * (now - self._updated))
        if self._target_steps is not None and (
            (self.velocity_steps_s >= 0 and next_position >= self._target_steps)
            or (self.velocity_steps_s < 0 and next_position <= self._target_steps)
        ):
            self.position_steps, self.velocity_steps_s = self._target_steps, 0
            self._target_steps = None
        else:
            self.position_steps = next_position
        self._updated = now

    def read_position(self) -> PositionReading:
        self._advance()
        return PositionReading.now(self.position_steps)

    def read_velocity(self) -> VelocityReading:
        self._advance()
        return VelocityReading.now(self.velocity_steps_s)

    def read_error(self) -> int:
        return 0

    def read_configuration(self) -> TranslationConfiguration:
        return TranslationConfiguration(256, False)

    def verify_configuration(self) -> TranslationConfiguration:
        return self.read_configuration()

    def set_reference_mm(
        self, value_mm: Decimal | float | int | str = 0
    ) -> ReferenceUpdate:
        self._advance()
        previous = microsteps_to_mm(self.position_steps)
        self.position_steps = mm_to_microsteps(value_mm)
        if self._target_steps is not None:
            self._target_steps += self.position_steps - mm_to_microsteps(previous)
        reference = microsteps_to_mm(self.position_steps)
        return ReferenceUpdate(previous, reference, None, None)

    def start_velocity(
        self,
        signed_speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> VelocityReading:
        self._advance()
        value = Decimal(str(signed_speed))
        magnitude = profile.to_microsteps_per_second(abs(value))
        self.velocity_steps_s = magnitude if value >= 0 else -magnitude
        self._target_steps = None
        return VelocityReading.now(self.velocity_steps_s)

    def stop(self) -> None:
        self._advance()
        self.velocity_steps_s = 0
        self._target_steps = None

    def move_to_mm(
        self,
        target_mm: Decimal | float | int | str,
        speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> None:
        self._advance()
        magnitude = profile.to_microsteps_per_second(speed)
        self._target_steps = mm_to_microsteps(target_mm)
        self.velocity_steps_s = (
            magnitude if self._target_steps > self.position_steps else
            -magnitude if self._target_steps < self.position_steps else 0
        )

    def close(self) -> None:
        self.stop()
