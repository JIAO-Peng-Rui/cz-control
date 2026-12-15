"""GUI-friendly synchronous controller for the furnace translation axis."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_CEILING
import re
from threading import Lock
from types import TracebackType
from typing import Self

from .errors import TranslationControllerError, TranslationProtocolError, TranslationSafetyError
from .model import (
    MICROSTEPS_PER_MOTOR_REVOLUTION,
    MotionProfile,
    PositionReading,
    ReferenceUpdate,
    TranslationConfiguration,
    VelocityReading,
    describe_error,
    quantize_position_mm,
)
from .transport import MCodeTransport


_INTEGER_AT_END = re.compile(r"(?:^|[=,:?\s])([+-]?\d+)\s*$")

# The installed mechanics move downward for positive native MDrive counts.
# The furnace-facing coordinate convention is positive=up, negative=down.
_CONTROLLER_TO_ENGINEERING_SIGN = -1


@dataclass(frozen=True, slots=True)
class TranslationSafetySettings:
    minimum_position_mm: Decimal | None = None
    maximum_position_mm: Decimal | None = None
    allow_unbounded_positioning: bool = False
    ramp_seconds: Decimal = Decimal("0.5")
    legacy_initial_velocity: int = 70

    def __post_init__(self) -> None:
        if self.ramp_seconds <= 0:
            raise ValueError("ramp_seconds must be positive")
        if self.legacy_initial_velocity < 1:
            raise ValueError("legacy_initial_velocity must be positive")
        if (
            self.minimum_position_mm is not None
            and self.maximum_position_mm is not None
            and self.minimum_position_mm >= self.maximum_position_mm
        ):
            raise ValueError("minimum position must be below maximum position")


class TranslationController:
    """Synchronous MDrive API intended for use in a dedicated GUI worker."""

    def __init__(
        self,
        transport: MCodeTransport,
        safety: TranslationSafetySettings | None = None,
    ) -> None:
        self.transport = transport
        self.safety = safety or TranslationSafetySettings()
        self._lock = Lock()

    def read_position(self) -> PositionReading:
        native_microsteps = self._query_int("PR P")
        return PositionReading.now(
            _CONTROLLER_TO_ENGINEERING_SIGN * native_microsteps
        )

    def read_velocity(self) -> VelocityReading:
        native_microsteps_per_second = self._query_int("PR V")
        return VelocityReading.now(
            _CONTROLLER_TO_ENGINEERING_SIGN * native_microsteps_per_second
        )

    def read_error(self) -> int:
        return self._query_int("PR ER")

    def read_configuration(self) -> TranslationConfiguration:
        resolution = self._query_int("PR MS")
        encoder_enabled = bool(self._query_int("PR EE"))
        return TranslationConfiguration(resolution, encoder_enabled)

    def verify_configuration(self) -> TranslationConfiguration:
        configuration = self.read_configuration()
        if configuration.encoder_enabled:
            raise TranslationSafetyError(
                "encoder mode EE=1 changes movement units from microsteps to encoder "
                "counts; this driver is calibrated for EE=0"
            )
        if configuration.microsteps_per_revolution != MICROSTEPS_PER_MOTOR_REVOLUTION:
            raise TranslationSafetyError(
                "controller microstep configuration does not match 51,200 "
                f"microsteps/revolution (PR MS returned {configuration.microstep_resolution})"
            )
        return configuration

    def set_reference_mm(
        self, value_mm: Decimal | float | int | str = 0
    ) -> ReferenceUpdate:
        previous = self.read_position().mm
        position = quantize_position_mm(value_mm)
        native_microsteps = _CONTROLLER_TO_ENGINEERING_SIGN * position.microsteps
        self._execute_checked((f"P={native_microsteps}",))
        shift = position.actual_mm - previous
        minimum = (
            self.safety.minimum_position_mm + shift
            if self.safety.minimum_position_mm is not None
            else None
        )
        maximum = (
            self.safety.maximum_position_mm + shift
            if self.safety.maximum_position_mm is not None
            else None
        )
        self.safety = replace(
            self.safety,
            minimum_position_mm=minimum,
            maximum_position_mm=maximum,
        )
        return ReferenceUpdate(previous, position.actual_mm, minimum, maximum)

    def stop(self) -> None:
        # Stopping must remain possible with a pending limit/error, and must not
        # clear that evidence. A velocity read is an acknowledgement, not a
        # promise that deceleration has already completed.
        with self._lock:
            self.transport.transact(("SL 0",), "PR V")

    def start_velocity(
        self,
        signed_speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> VelocityReading:
        value = Decimal(str(signed_speed))
        if value == 0:
            self.stop()
            return VelocityReading.now(0)
        target = profile.to_microsteps_per_second(abs(value))
        if target < 2:
            raise TranslationSafetyError("requested speed rounds below 2 microsteps/s")
        direction = 1 if value > 0 else -1
        native_direction = _CONTROLLER_TO_ENGINEERING_SIGN * direction
        vi, acceleration = self._motion_parameters(target)
        self._execute_checked(
            (
                f"VI={vi}",
                f"VM={target}",
                f"A={acceleration}",
                f"D={acceleration}",
                f"SL {native_direction * target}",
            )
        )
        return VelocityReading.now(direction * target)

    def move_to_mm(
        self,
        target_mm: Decimal | float | int | str,
        speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> None:
        target = Decimal(str(target_mm))
        self._check_position_limit(target)
        position = quantize_position_mm(target)
        native_microsteps = _CONTROLLER_TO_ENGINEERING_SIGN * position.microsteps
        velocity = profile.quantize_speed(speed).microsteps_per_second
        if velocity < 2:
            raise TranslationSafetyError("requested speed rounds below 2 microsteps/s")
        vi, acceleration = self._motion_parameters(velocity)
        self._execute_checked(
            (
                f"VI={vi}",
                f"VM={velocity}",
                f"A={acceleration}",
                f"D={acceleration}",
                f"MA {native_microsteps}",
            )
        )

    def move_relative_mm(
        self,
        distance_mm: Decimal | float | int | str,
        speed: Decimal | float | int | str,
        *,
        profile: MotionProfile,
    ) -> None:
        distance = Decimal(str(distance_mm))
        target = self.read_position().mm + distance
        self._check_position_limit(target)
        position = quantize_position_mm(distance)
        native_microsteps = _CONTROLLER_TO_ENGINEERING_SIGN * position.microsteps
        velocity = profile.quantize_speed(speed).microsteps_per_second
        if velocity < 2:
            raise TranslationSafetyError("requested speed rounds below 2 microsteps/s")
        vi, acceleration = self._motion_parameters(velocity)
        self._execute_checked(
            (
                f"VI={vi}",
                f"VM={velocity}",
                f"A={acceleration}",
                f"D={acceleration}",
                f"MR {native_microsteps}",
            )
        )

    def _motion_parameters(self, maximum_velocity: int) -> tuple[int, int]:
        # The old fixed VI=70 failed whenever VM was below 70.
        initial = min(self.safety.legacy_initial_velocity, max(1, maximum_velocity // 2))
        if initial >= maximum_velocity:
            initial = maximum_velocity - 1
        acceleration = int(
            (Decimal(maximum_velocity - initial) / self.safety.ramp_seconds).to_integral_value(
                rounding=ROUND_CEILING
            )
        )
        return initial, max(1, acceleration)

    def _check_position_limit(self, target: Decimal) -> None:
        minimum = self.safety.minimum_position_mm
        maximum = self.safety.maximum_position_mm
        if minimum is None or maximum is None:
            if self.safety.allow_unbounded_positioning:
                return
            raise TranslationSafetyError(
                "absolute/relative positioning is locked until both software travel "
                "limits are configured"
            )
        if not minimum <= target <= maximum:
            raise TranslationSafetyError(
                f"target {target} mm is outside [{minimum}, {maximum}] mm"
            )

    def _query_int(self, query: str) -> int:
        with self._lock:
            response = self.transport.transact((), query)
        return self._parse_integer(query, response)

    def _execute_checked(self, commands: tuple[str, ...]) -> None:
        with self._lock:
            # Never silently acknowledge an existing fault before a new move.
            flag = self.transport.transact((), "PR EF")
            if self._parse_integer("PR EF", flag):
                response = self.transport.transact((), "PR ER")
                code = self._parse_integer("PR ER", response)
                raise TranslationControllerError(code, describe_error(code))
            response = self.transport.transact(commands, "PR ER")
        code = self._parse_integer("PR ER", response)
        if code != 0:
            raise TranslationControllerError(code, describe_error(code))

    @staticmethod
    def _parse_integer(query: str, response: str) -> int:
        match = _INTEGER_AT_END.search(response.strip())
        if match is None:
            raise TranslationProtocolError(
                f"expected integer response to {query!r}, received {response!r}"
            )
        return int(match.group(1))

    def close(self) -> None:
        self.transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
