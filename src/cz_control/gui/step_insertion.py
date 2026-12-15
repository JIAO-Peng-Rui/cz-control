"""Worker-owned, feedback-driven staged seed insertion; no sleeps or UI calls."""

from dataclasses import dataclass, field, replace
from _thread import LockType
from decimal import Decimal
import math
from threading import Event, Lock
import time
from typing import Any, Callable
from uuid import uuid4

from cz_control.devices.translation import MotionProfile, ReferenceUpdate, TranslationSafetyError
from cz_control.devices.translation.model import (
    microsteps_per_second_to_mm_per_min, microsteps_to_mm, mm_to_microsteps,
)


STEP_DISTANCE_MM = Decimal("10")
STEP_DWELL_SECONDS = 90
POSITION_TOLERANCE_MM = microsteps_to_mm(1)


@dataclass(frozen=True, slots=True)
class StepFeedback:
    position_mm: Decimal
    velocity_mm_per_min: Decimal
    error_code: int


@dataclass(frozen=True, slots=True)
class StepPlan:
    start_mm: Decimal
    target_mm: Decimal
    requested_speed: Decimal
    speed_mm_per_min: Decimal
    minimum_mm: Decimal
    maximum_mm: Decimal
    waypoints: tuple[Decimal, ...]

    @property
    def estimated_seconds(self) -> float:
        return float((self.start_mm - self.target_mm) / self.speed_mm_per_min * 60) + (
            max(0, len(self.waypoints) - 1) * STEP_DWELL_SECONDS
        )


@dataclass(frozen=True, slots=True)
class StepProgress:
    phase: str = "idle"
    step: int = 0
    total: int = 0
    completed: int = 0
    target_mm: Decimal | None = None
    waypoint_mm: Decimal | None = None
    wait_seconds: int = 0
    message: str = "Not started"
    run_id: str | None = None

    @property
    def active(self) -> bool:
        return self.phase in {"moving", "waiting"}


@dataclass
class StepPermit:
    """Per-run cancellation and GUI heartbeat, safe to share with the worker."""

    last_heartbeat: float
    approved_at: float = field(init=False)
    run_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    cancelled: Event = field(default_factory=Event)
    _lock: LockType = field(default_factory=Lock, repr=False)

    def __post_init__(self) -> None:
        self.approved_at = self.last_heartbeat

    def heartbeat(self, now: float) -> None:
        with self._lock:
            self.last_heartbeat = now

    def is_responsive(self, now: float) -> bool:
        with self._lock:
            # A heartbeat can arrive after the worker captured ``now`` but
            # before it takes this lock. That newer heartbeat is still fresh.
            return max(0, now - self.last_heartbeat) <= 5

    def may_start(self, now: float) -> bool:
        return (not self.cancelled.is_set() and self.is_responsive(now)
                and 0 <= now - self.approved_at <= 5)


def build_step_plan(
    start: Decimal, target: Decimal, speed: Decimal,
    minimum: Decimal | None, maximum: Decimal | None,
) -> StepPlan:
    if any(value is None or not value.is_finite() for value in (start, target, speed, minimum, maximum)):
        raise TranslationSafetyError("Step mode requires finite positions, speed, and measured travel limits")
    if minimum >= maximum or not minimum <= start <= maximum:
        raise TranslationSafetyError("Current position must be inside the saved travel range")
    if not minimum <= target <= maximum:
        raise TranslationSafetyError(f"Target must be inside [{minimum}, {maximum}] mm")
    if not Decimal(1) <= speed <= Decimal(120):
        raise TranslationSafetyError("Step speed must be between 1 and 120 mm/min")
    start_steps, target_steps = mm_to_microsteps(start), mm_to_microsteps(target)
    if abs(start_steps) >= 2**31 or abs(target_steps) >= 2**31:
        raise TranslationSafetyError("Position exceeds the controller's signed 32-bit counter range")
    if target_steps >= start_steps:
        raise TranslationSafetyError("Step insertion is downward only: target must be below the current position")
    actual_target = microsteps_to_mm(target_steps)
    if not minimum <= actual_target <= maximum:
        raise TranslationSafetyError("Quantized target crosses a travel limit")
    waypoints = []
    position = start_steps
    while position > target_steps:
        position = max(target_steps, position - mm_to_microsteps(STEP_DISTANCE_MM))
        waypoint = microsteps_to_mm(position)
        if not minimum <= waypoint <= maximum:
            raise TranslationSafetyError("A step crosses a travel limit")
        waypoints.append(waypoint)
    return StepPlan(
        microsteps_to_mm(start_steps), actual_target, speed,
        MotionProfile.SETUP.quantize_speed(speed).actual,
        minimum, maximum, tuple(waypoints),
    )


class TranslationRuntime:
    """Serialize manual motion and staged insertion in the existing axis worker."""

    def __init__(
        self, axis: Any, minimum: Decimal, maximum: Decimal, *,
        monotonic: Callable[[], float] = time.monotonic, feedback_timeout: float = 5,
    ) -> None:
        self.axis = axis
        self.minimum, self.maximum = minimum, maximum
        self._clock = monotonic
        self._feedback_timeout = feedback_timeout
        self._plan: StepPlan | None = None
        self._permit: StepPermit | None = None
        self._phase = "idle"
        self._index = self._completed = self._arrivals = 0
        self._message = "Not started"
        self._deadline = self._last_poll = 0.0
        self._last_position: Decimal | None = None
        self._limit_sequence = 0

    @property
    def active(self) -> bool:
        return self._phase in {"moving", "waiting"}

    @property
    def step_progress(self) -> StepProgress:
        plan = self._plan
        return StepProgress(
            self._phase, self._index + 1 if plan else 0,
            len(plan.waypoints) if plan else 0, self._completed,
            plan.target_mm if plan else None,
            plan.waypoints[self._index] if plan else None,
            max(0, math.ceil(self._deadline - self._clock())) if self._phase == "waiting" else 0,
            self._message, self._permit.run_id if self._permit else None,
        )

    def _idle_only(self) -> None:
        if self.active:
            raise TranslationSafetyError("Stop the Step sequence before changing motion or the zero reference")

    def _sample(self) -> StepFeedback:
        return StepFeedback(self.axis.read_position().mm, self.axis.read_velocity().mm_per_min,
                            self.axis.read_error())

    def sample_step_position(self) -> StepFeedback:
        self._idle_only()
        return self._sample()

    def prepare_step_plan(self, target: Decimal, speed: Decimal) -> StepPlan:
        self._idle_only()
        self.axis.verify_configuration()
        current = self._sample()
        if current.error_code or current.velocity_mm_per_min != 0:
            raise TranslationSafetyError("Step insertion requires a stopped axis with no controller error")
        return build_step_plan(current.position_mm, target, speed, self.minimum, self.maximum)

    def start_step(self, approved: StepPlan, permit: StepPermit) -> StepProgress:
        self._idle_only()
        if not permit.may_start(self._clock()):
            raise TranslationSafetyError("Step start was cancelled or its confirmation expired")
        # Re-read after the operator's final confirmation; never act on stale coordinates.
        plan = self.prepare_step_plan(approved.target_mm, approved.requested_speed)
        if plan != approved:
            raise TranslationSafetyError("Position, travel limits or plan changed; review a fresh Step plan")
        if not permit.may_start(self._clock()):
            raise TranslationSafetyError("Step start was cancelled or its confirmation expired")
        self._plan, self._permit = plan, permit
        self._limit_sequence = getattr(getattr(self.axis, "status", None), "trip_sequence", 0)
        self._index = self._completed = self._arrivals = 0
        self._phase = "moving"
        try:
            self._command_waypoint(plan.start_mm)
        except Exception as error:
            self._abort(f"Step command failed: {error}")
            raise TranslationSafetyError(self._message) from error
        return self.step_progress

    def _command_waypoint(self, current: Decimal) -> None:
        plan = self._plan
        target = plan.waypoints[self._index]
        if self._permit.cancelled.is_set() or not self._permit.is_responsive(self._clock()):
            raise TranslationSafetyError("Step sequence cancelled or GUI heartbeat lost")
        if not self.minimum <= target < current <= self.maximum or current - target > STEP_DISTANCE_MM + POSITION_TOLERANCE_MM:
            raise TranslationSafetyError("Next step is not a downward move within the saved limits")
        self.axis.move_to_mm(target, plan.speed_mm_per_min, profile=MotionProfile.SETUP)
        now = self._clock()
        expected = float((current - target) / plan.speed_mm_per_min * 60)
        self._deadline = now + expected + max(30.0, expected * 0.5)
        self._last_poll = now
        self._last_position = current
        self._arrivals = 0
        self._phase = "moving"
        self._message = f"Moving down to {target:+.3f} mm"

    def _abort(self, message: str, *, phase: str = "fault") -> None:
        self._phase, self._message = phase, message
        if self._permit is not None:
            self._permit.cancelled.set()
        try:
            self.axis.stop()
        except Exception as error:
            self._message += f"; STOP NOT CONFIRMED: {error}"

    def poll_feedback(self) -> StepFeedback:
        try:
            current = self._sample()
            now = self._clock()
            if not self.active:
                return current
            status = getattr(self.axis, "status", None)
            if status is not None and (status.latched or not status.ready):
                raise TranslationSafetyError("Translation safety fault; Step sequence cancelled")
            if status is not None and status.trip_sequence != self._limit_sequence:
                raise TranslationSafetyError("Limit switch reached; Step sequence cancelled")
            if self._permit.cancelled.is_set():
                self._abort("Cancelled by operator", phase="stopped")
                return current
            if not self._permit.is_responsive(now) or now - self._last_poll > self._feedback_timeout:
                raise TranslationSafetyError("Feedback or GUI heartbeat overdue; sequence cancelled")
            self._last_poll = now
            if (not current.position_mm.is_finite() or not current.velocity_mm_per_min.is_finite()
                    or current.error_code or not self.minimum <= current.position_mm <= self.maximum):
                raise TranslationSafetyError("Controller fault, invalid feedback or travel limit exceeded")
            if current.velocity_mm_per_min > 0:
                raise TranslationSafetyError("Upward motion detected during downward Step insertion")
            if self._last_position is not None and current.position_mm > self._last_position + POSITION_TOLERANCE_MM:
                raise TranslationSafetyError("Position increased unexpectedly; the reference or motion changed")
            if abs(current.velocity_mm_per_min) > self._plan.speed_mm_per_min + microsteps_per_second_to_mm_per_min(2):
                raise TranslationSafetyError("Reported speed exceeds the approved Step moving speed")
            self._last_position = current.position_mm
            waypoint = self._plan.waypoints[self._index]
            if current.position_mm < waypoint - POSITION_TOLERANCE_MM:
                raise TranslationSafetyError("Position passed the commanded waypoint")
            arrived = (abs(current.position_mm - waypoint) <= POSITION_TOLERANCE_MM
                       and current.velocity_mm_per_min == 0)
            if self._phase == "moving":
                if now > self._deadline:
                    raise TranslationSafetyError("Step arrival timed out")
                self._arrivals = self._arrivals + 1 if arrived else 0
                if self._arrivals >= 2:
                    self._completed += 1
                    if self._completed == len(self._plan.waypoints):
                        self._phase, self._message = "complete", "Target reached; sequence complete"
                    else:
                        self._phase = "waiting"
                        self._deadline = now + STEP_DWELL_SECONDS
                        self._message = "Stationary thermal-equilibration pause"
            elif self._phase == "waiting":
                if not arrived:
                    raise TranslationSafetyError("Axis moved during the stationary pause")
                if now >= self._deadline:
                    self._index += 1
                    self._command_waypoint(current.position_mm)
            return current
        except Exception as error:
            if self.active:
                self._abort(f"Step cancelled: {error}")
                raise TranslationSafetyError(self._message) from error
            raise

    def stop(self) -> None:
        if self.active:
            self._phase, self._message = "stopped", "Cancelled by operator"
        if self._permit is not None:
            self._permit.cancelled.set()
        self.axis.stop()

    def stop_step_sequence(self) -> StepProgress:
        self.stop()
        return self.step_progress

    def move_to_mm(self, *args, **kwargs):
        self._idle_only()
        return self.axis.move_to_mm(*args, **kwargs)

    def start_velocity(self, *args, **kwargs):
        self._idle_only()
        return self.axis.start_velocity(*args, **kwargs)

    def set_reference_mm(self, value) -> ReferenceUpdate:
        self._idle_only()
        update = self.axis.set_reference_mm(value)
        shift = update.new_reference_mm - update.previous_position_mm
        self.minimum = (update.minimum_position_mm if update.minimum_position_mm is not None else
                        self.minimum + shift if self.minimum is not None else None)
        self.maximum = (update.maximum_position_mm if update.maximum_position_mm is not None else
                        self.maximum + shift if self.maximum is not None else None)
        return replace(update, minimum_position_mm=self.minimum, maximum_position_mm=self.maximum)

    def verify_configuration(self):
        return self.axis.verify_configuration()

    @property
    def limit_status(self):
        return getattr(self.axis, "status", None)

    def safety_action(self, name: str, *args, **kwargs):
        self._idle_only()
        if name not in {"refresh_limits", "configure_limits", "restore_agreed_setup", "begin_limit_test", "cancel_limit_test",
                        "acknowledge_limits", "save_limit_setup", "recover_from_limit"}:
            raise TranslationSafetyError("Unknown safety setup action")
        method = getattr(self.axis, name, None)
        if method is None:
            raise TranslationSafetyError("Hardware commissioning is available only in a physical session")
        return method(*args, **kwargs)

    def close(self) -> None:
        if self._permit is not None:
            self._permit.cancelled.set()
        try:
            if self.active:
                self.stop()
        finally:
            self.axis.close()
