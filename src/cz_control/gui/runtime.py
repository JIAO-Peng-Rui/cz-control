"""Threading and immutable snapshots shared by the desktop GUI."""

from __future__ import annotations

from collections import deque, OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from queue import Empty, Queue
from threading import BoundedSemaphore, Event, Lock, Thread
from uuid import uuid4
import time
from typing import Any, Callable, Generic, TypeVar

from cz_control.devices.generator import OperatingState, RegulationMode
from cz_control.devices.translation.limit_safety import LimitStatus
from .step_insertion import StepProgress, TranslationRuntime


T = TypeVar("T")


class GeneratorReviewRequired(ValueError):
    """A ramp was refused after a successful read of a cleared generator."""


@dataclass(frozen=True, slots=True)
class DeviceEvent:
    device: str
    kind: str
    payload: object
    received_at: datetime
    monotonic_s: float | None = None

    @classmethod
    def now(cls, device: str, kind: str, payload: object) -> "DeviceEvent":
        return cls(device, kind, payload, datetime.now(timezone.utc), time.monotonic())


@dataclass(frozen=True, slots=True)
class GeneratorSnapshot:
    selected_mode: RegulationMode
    operating_state: OperatingState
    setpoint_percent: Decimal
    actual_power_percent: Decimal
    remote_label: str
    ready: bool
    switching_on: bool
    contactor_on: bool
    fault_count: int
    fault_number: int
    ramp_active: bool
    ramp_target_percent: Decimal | None
    fault_function: int = 500
    output_interlock: str = ""
    working_power_percent: Decimal | None = None
    calculated_power_percent: Decimal | None = None
    voltage_percent: Decimal | None = None
    current_percent: Decimal | None = None
    load_ratio: Decimal | None = None
    load_reference: Decimal | None = None
    load_change_percent: Decimal | None = None
    load_warning: str = ""
    control_note: str = ""
    voltage_acquired_at: datetime | None = None
    current_acquired_at: datetime | None = None
    pdc_acquired_at: datetime | None = None
    nominal_acquired_at: datetime | None = None
    power_basis: str = "PDC"
    cooling_review_required: bool = False
    cooling_trip_id: int = 0
    cooling_reset_review_id: int = 0
    recovery_count: int = 0
    recovery_note: str = ""

    @property
    def cooling_review_pending(self) -> bool:
        return self.cooling_review_required and not (self.fault_count or self.fault_number)

    @property
    def actual_control_power_percent(self) -> Decimal | None:
        """UI/control power basis; the raw PDC readback remains separate.

        Keep the original dataclass fields for recording compatibility. In UDC,
        nominal setpoint is voltage and PDC must not substitute for U*I power.
        Missing UDC feedback is unavailable, never a different power scale.
        """
        if self.calculated_power_percent is not None:
            return self.calculated_power_percent
        return self.actual_power_percent if self.selected_mode is not RegulationMode.UDC and self.power_basis=="PDC" else None

    @property
    def working_control_power_percent(self) -> Decimal | None:
        if self.working_power_percent is not None:
            return self.working_power_percent
        return self.setpoint_percent if self.selected_mode is RegulationMode.PDC and self.power_basis=="PDC" else None

    @property
    def target_power_percent(self) -> Decimal | None:
        return self.ramp_target_percent if self.ramp_target_percent is not None else self.working_control_power_percent


@dataclass(frozen=True, slots=True)
class BalanceSnapshot:
    value: Decimal
    unit: str
    stable: bool


@dataclass(frozen=True, slots=True)
class TranslationSnapshot:
    position_mm: Decimal
    velocity_mm_per_min: Decimal
    error_code: int
    step_progress: StepProgress | None = None
    limit_status: LimitStatus | None = None


@dataclass(frozen=True, slots=True)
class RotationSnapshot:
    actual_rpm: int
    requested_rpm: int
    enabled: bool
    error_bits: int


class DeviceWorker(Generic[T]):
    """Own one synchronous device and serialize all access to it."""

    def __init__(
        self,
        name: str,
        device: T,
        poll: Callable[[T], object],
        events: Queue[DeviceEvent],
        *,
        interval_seconds: float,
        shutdown: Callable[[T], object] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("polling interval must be positive")
        self.name = name
        self.device = device
        self.poll = poll
        self.events = events
        if isinstance(device, GeneratorRuntime):
            device.on_command_sample = self._publish_reading
            device.on_cooling_trip = self.events.put
        self.interval_seconds = interval_seconds
        self.shutdown = shutdown
        self._monotonic = monotonic
        self._commands: Queue[tuple[str, Callable[[T], object], str]] = Queue(maxsize=64)
        self._slots = BoundedSemaphore(self._commands.maxsize)
        self.shutdown_error = ""
        self._urgent: OrderedDict[str, tuple] = OrderedDict()
        self._urgent_lock = Lock()
        self._translation_fault = False
        self._last_limit_sequence = 0
        self._last_poll_error = None
        self._stop = Event()
        self._thread: Thread | None = None

    def _publish_reading(self, snapshot):
        self.events.put(DeviceEvent.now(self.name, "reading", snapshot))

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self.shutdown_error = ""
        self._thread = Thread(
            target=self._run,
            name=f"cz-{self.name}-worker",
            daemon=True,
        )
        self._thread.start()

    def submit(self, label: str, action: Callable[[T], object], *, always_run: bool = False) -> None:
        if not self.running:
            raise RuntimeError(f"{self.name} worker is not running")
        request_id = uuid4().hex
        request = DeviceEvent.now(self.name, "command_requested", {"label": label, "request_id": request_id})
        command = (label, action, request_id)
        # Reserve capacity before recording acceptance. A fast worker must
        # never finish a tare before the backend knows its reference changed.
        with self._urgent_lock:
            if always_run:
                if label not in self._urgent and len(self._urgent) >= 16:
                    raise RuntimeError("Too many different urgent commands pending")
                self.events.put(request)
                self._urgent[label] = command
                return
            if not self._slots.acquire(blocking=False):
                raise RuntimeError(f"{self.name} command queue is full; request was not accepted")
            try:
                self.events.put(request)
                self._commands.put_nowait(command)
            except Exception:
                self._slots.release()
                raise

    def _cancel_command(self, command) -> None:
        label, _, request_id = command
        if label in {"tare", "set reference zero"}:
            self.events.put(DeviceEvent.now(self.name, "reference_cancelled",
                                           {"label": label, "request_id": request_id}))
        self.events.put(DeviceEvent.now(self.name, "cancelled", label))

    def _cancel_pending(self) -> None:
        """Only normal commands live here. Urgent Stops have their own mailbox."""
        for _ in range(self._commands.qsize()):
            try:
                command = self._commands.get_nowait()
            except Empty:
                break
            self._slots.release()
            self._cancel_command(command)

    def stop(self, *, timeout_seconds: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_seconds)

    def _run(self) -> None:
        next_poll = self._monotonic()
        self.events.put(DeviceEvent.now(self.name, "state", "connected"))
        try:
            while not self._stop.is_set():
                now = self._monotonic()
                wait = max(0.0, min(0.1, next_poll - now))
                with self._urgent_lock:
                    urgent = bool(self._urgent)
                    command = self._urgent.popitem(last=False)[1] if urgent else None
                if command is None:
                    try:
                        command = self._commands.get(timeout=wait)
                        self._slots.release()
                    except Empty:
                        command = None
                    # A Stop arriving during the wait overtakes normal commands.
                    with self._urgent_lock:
                        if self._urgent:
                            if command is not None:
                                self._cancel_command(command)
                            command = self._urgent.popitem(last=False)[1]
                            urgent = True
                if self._stop.is_set():
                    if command is not None:
                        self._cancel_command(command)
                    break

                if command is not None:
                    label, action, request_id = command
                    if urgent:
                        self._cancel_pending()
                    try:
                        result = action(self.device)
                    except GeneratorReviewRequired as error:
                        # The command's fresh reading still describes the device.
                        # An "error" would discard it and mark the generator stale.
                        self.events.put(DeviceEvent.now(self.name, "command_blocked",
                            {"label": label, "request_id": request_id, "reason": str(error)}))
                    except Exception as error:
                        if label in {"tare", "set reference zero"}:
                            self.events.put(DeviceEvent.now(self.name, "reference_failed",
                                {"label": label, "request_id": request_id, "reason": str(error)}))
                        self.events.put(DeviceEvent.now(self.name, "error", error))
                    else:
                        self.events.put(
                            DeviceEvent.now(
                                self.name,
                                "command",
                                {"label": label, "result": result, "request_id": request_id},
                            )
                        )

                now = self._monotonic()
                if now >= next_poll and not self._stop.is_set():
                    try:
                        snapshot = self.poll(self.device)
                    except Exception as error:
                        if self.name == "translation":
                            status = getattr(self.device, "limit_status", None)
                            if status and "STOP NOT CONFIRMED" in status.reason:
                                error = RuntimeError(status.reason)
                        signature = (type(error), str(error))
                        if self.name != "translation" or signature != self._last_poll_error:
                            self.events.put(DeviceEvent.now(self.name, "error", error))
                        self._last_poll_error = signature
                        if self.name == "translation" and not self._translation_fault:
                            self._cancel_pending()
                            self._translation_fault = True
                    else:
                        self._last_poll_error = None
                        safety = getattr(snapshot, "limit_status", None)
                        faulted = safety is not None and safety.latched
                        if self.name == "translation":
                            sequence = getattr(safety, "trip_sequence", 0)
                            if (faulted and not self._translation_fault) or sequence != self._last_limit_sequence:
                                self._cancel_pending()
                            self._last_limit_sequence = sequence
                            self._translation_fault = faulted
                        self._publish_reading(snapshot)
                    next_poll = now + self.interval_seconds
        finally:
            problems = []
            if self.shutdown is not None:
                try:
                    self.shutdown(self.device)
                except Exception as error:
                    problems.append(f"Shutdown command unconfirmed: {error}")
                    self.events.put(DeviceEvent.now(self.name, "error", error))
            try:
                close = getattr(self.device, "close", None)
                if close is not None:
                    close()
            except Exception as error:
                problems.append(f"Device close unconfirmed: {error}")
                self.events.put(DeviceEvent.now(self.name, "error", error))
            self.shutdown_error = " · ".join(problems)
            self.events.put(DeviceEvent.now(self.name, "shutdown_result", {"error": self.shutdown_error}))
            self._cancel_pending()
            self.events.put(DeviceEvent.now(self.name, "state", "disconnected"))


@dataclass(slots=True)
class _RampPlan:
    initial_percent: Decimal
    target_percent: Decimal
    slope_percent_per_hour: Decimal
    started_at: float
    last_raw: int


class GeneratorRuntime:
    """Generator wrapper whose ramp scheduler runs in its single worker."""

    def __init__(
        self,
        generator: Any,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.generator = generator
        self.on_command_sample: Callable[[GeneratorSnapshot], None] | None = None
        self.on_cooling_trip: Callable[[DeviceEvent], None] | None = None
        self._monotonic = monotonic
        self._ramp: _RampPlan | None = None
        self.output_interlock = ""
        self._was_output_on = False
        self._trip_stop_attempted = False
        settings = getattr(generator, "settings", None)
        self._manage_output = settings is None or settings.output_changes_enabled and settings.writes_enabled

    def enable_output(self) -> None:
        self.cancel_ramp()
        try:
            self.generator.enable_output()
        except Exception as error:
            self._trip(f"Output enable not confirmed: {error}")
            raise
        self.output_interlock = ""
        self._was_output_on = True
        self._trip_stop_attempted = False

    def disable_output(self) -> None:
        self.cancel_ramp()
        self._was_output_on = False
        try:
            self.generator.disable_output()
            # Do not leave a stored nonzero request waiting for the next enable.
            self.generator.set_power_setpoint_percent(0)
        except Exception as error:
            self.output_interlock = f"Output OFF / zero setpoint not confirmed: {error}"
            raise

    def shutdown(self) -> None:
        self.cancel_ramp()
        settings = getattr(self.generator, "settings", None)
        if settings is None or settings.output_changes_enabled and settings.writes_enabled:
            self.disable_output()

    def _trip(self, reason: str) -> None:
        self.cancel_ramp()
        self._was_output_on = False
        if not self.output_interlock:
            self.output_interlock = reason + "; manual review and zero-setpoint enable required"
        if self._trip_stop_attempted:
            return
        self._trip_stop_attempted = True
        settings = getattr(self.generator, "settings", None)
        if settings is None or settings.output_changes_enabled and settings.writes_enabled:
            try:
                self.generator.disable_output()
            except Exception as error:
                self.output_interlock += f". OFF not confirmed: {error}"

    def start_ramp(
        self,
        target_percent: Decimal | float | int | str,
        slope_percent_per_hour: Decimal | float | int | str,
    ) -> Decimal:
        target = self.generator.validate_power_setpoint_percent(target_percent)
        slope = Decimal(str(slope_percent_per_hour))
        if not slope.is_finite() or slope <= 0:
            raise ValueError("ramp slope must be positive")
        if self.generator.read_regulation_mode() is not RegulationMode.PDC:
            raise ValueError("power ramping requires PDC regulation mode")
        faults = self.generator.read_fault_summary()
        if faults.count or faults.fault_number:
            self._trip(f"Generator fault {faults.function_number}/{faults.fault_number:02d}")
            raise ValueError(self.output_interlock)
        if self.output_interlock and target != 0:
            raise ValueError(self.output_interlock)
        current = self.generator.read_power_setpoint_percent()
        self._ramp = _RampPlan(
            current.percent,
            target,
            slope,
            self._monotonic(),
            current.raw,
        )
        return target

    def cancel_ramp(self) -> None:
        """Stop future setpoint changes without changing the current setpoint."""
        self._ramp = None

    def poll(self) -> GeneratorSnapshot:
        try:
            return self._poll_checked()
        except Exception as error:
            self._trip(f"Generator feedback / ramp failed: {error}")
            raise

    def _poll_checked(self) -> GeneratorSnapshot:
        # Inspect health before advancing a ramp. No reset or ON command is
        # ever sent from polling; a recovered link/fault does not resume a ramp.
        faults = self.generator.read_fault_summary()
        mode = self.generator.read_regulation_mode()
        operating = self.generator.read_operating_state()
        status = self.generator.read_status()
        if faults.count or faults.fault_number:
            self._trip(f"Generator fault {faults.function_number}/{faults.fault_number:02d}")
        elif self._was_output_on and (operating is OperatingState.OFF or not status.switching_on):
            self._trip("Generator power output stopped unexpectedly")
        elif (self._ramp is not None or self._was_output_on) and (mode is not RegulationMode.PDC or status.remote_control_mode is None or status.remote_control_mode.name not in {"RS232", "RS485"}):
            self._trip("Generator regulation / remote-control mode changed")
        if not self.output_interlock or self._ramp is not None and self._ramp.target_percent == 0:
            self._advance_ramp()
        setpoint = self.generator.read_power_setpoint_percent()
        actual = self.generator.read_actual_power_percent()
        if self.output_interlock and operating is OperatingState.ON:
            # A trip may have just blocked/OFF'd output. Publish confirmed state,
            # not the ON reading acquired before that action.
            operating = self.generator.read_operating_state()
            status = self.generator.read_status()
        if not self.output_interlock:
            self._was_output_on = self._manage_output and operating is OperatingState.ON and status.switching_on
        remote = status.remote_control_mode
        return GeneratorSnapshot(
            selected_mode=mode,
            operating_state=operating,
            setpoint_percent=setpoint.percent,
            actual_power_percent=actual.percent,
            remote_label=remote.name if remote is not None else f"UNKNOWN({status.remote_control_code})",
            ready=status.circuit_ready,
            switching_on=status.switching_on,
            contactor_on=status.contactor_on,
            fault_count=faults.count,
            fault_number=faults.fault_number,
            ramp_active=self._ramp is not None,
            ramp_target_percent=(
                self._ramp.target_percent if self._ramp is not None else None
            ),
            fault_function=faults.function_number,
            output_interlock=self.output_interlock,
        )

    def close(self) -> None:
        self.generator.close()

    def _advance_ramp(self) -> None:
        plan = self._ramp
        if plan is None:
            return
        elapsed_hours = Decimal(str(self._monotonic() - plan.started_at)) / Decimal("3600")
        available_change = plan.slope_percent_per_hour * elapsed_hours
        total_change = abs(plan.target_percent - plan.initial_percent)
        applied_change = min(available_change, total_change)
        direction = Decimal("1") if plan.target_percent >= plan.initial_percent else Decimal("-1")
        requested = plan.initial_percent + direction * applied_change
        quantized = self.generator.validate_power_setpoint_percent(requested)
        raw = self.generator.scale.percent_to_raw(quantized)
        if raw != plan.last_raw:
            reading = self.generator.set_power_setpoint_percent(quantized)
            plan.last_raw = reading.raw
        if applied_change >= total_change:
            if plan.last_raw != self.generator.scale.percent_to_raw(plan.target_percent):
                self.generator.set_power_setpoint_percent(plan.target_percent)
            self._ramp = None


def poll_balance(balance: Any) -> BalanceSnapshot:
    reading = balance.read_immediate()
    return BalanceSnapshot(reading.value, reading.unit, reading.is_stable)


def poll_translation(axis: Any) -> TranslationSnapshot:
    if isinstance(axis, TranslationRuntime):
        reading = axis.poll_feedback()
        return TranslationSnapshot(
            reading.position_mm, reading.velocity_mm_per_min, reading.error_code, axis.step_progress,
            axis.limit_status,
        )
    position = axis.read_position()
    velocity = axis.read_velocity()
    return TranslationSnapshot(position.mm, velocity.mm_per_min, axis.read_error())


def poll_rotation(motor: Any) -> RotationSnapshot:
    # Match the legacy LabVIEW program: its ReadVelocityIsMust.vi selection
    # input is False, which requests the controller's mean velocity value.
    velocity = motor.read_velocity(realtime=False)
    status = motor.read_status()
    return RotationSnapshot(
        velocity.actual_rpm,
        velocity.requested_rpm,
        status.software_enabled and status.power_stage_enabled,
        motor.read_errors(),
    )


def set_rotation_speed_and_readback(motor: Any, rpm: int) -> RotationSnapshot:
    """Apply the validated zero-enable-target sequence and read the controller back."""
    motor.set_speed_rpm(0)
    motor.enable()
    motor.set_speed_rpm(rpm)
    return poll_rotation(motor)


class TimeSeries:
    """Small bounded series suitable for live plots and long-running UI summaries."""

    def __init__(self, maximum_points: int = 600) -> None:
        if maximum_points < 2:
            raise ValueError("maximum_points must be at least 2")
        self._points: deque[tuple[float, float]] = deque(maxlen=maximum_points)

    def append(self, timestamp: float, value: float) -> None:
        self._points.append((float(timestamp), float(value)))

    def points(self) -> tuple[tuple[float, float], ...]:
        return tuple(self._points)

    def clear(self) -> None:
        self._points.clear()
