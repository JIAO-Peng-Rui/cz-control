"""Time-based, bidirectional power-setpoint ramping."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
import time

from .interface import PowerGenerator
from .errors import GeneratorSafetyError
from .model import PowerReading, RegulationMode


@dataclass(frozen=True, slots=True)
class RampProgress:
    reading: PowerReading
    target_percent: Decimal
    elapsed_seconds: float
    complete: bool


def ramp_power_setpoint(
    generator: PowerGenerator,
    target_percent: Decimal | float | int | str,
    slope_percent_per_hour: Decimal | float | int | str,
    *,
    update_interval_seconds: float = 5.0,
    on_progress: Callable[[RampProgress], None] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> PowerReading:
    """Ramp to a target using percentage points per hour.

    The ideal setpoint is calculated from elapsed monotonic time instead of by
    accumulating increments, so scheduler delays do not distort the slope.
    """
    target = Decimal(str(target_percent))
    slope = Decimal(str(slope_percent_per_hour))
    if not Decimal("0") <= target <= Decimal("100"):
        raise ValueError("target_percent must be between 0 and 100")
    if slope <= 0:
        raise ValueError("slope_percent_per_hour must be positive")
    if update_interval_seconds <= 0:
        raise ValueError("update_interval_seconds must be positive")
    target = generator.validate_power_setpoint_percent(target)
    if generator.read_regulation_mode() is not RegulationMode.PDC:
        raise GeneratorSafetyError("Power ramping requires PDC regulation mode")

    initial = generator.read_power_setpoint_percent()
    start = initial.percent
    distance = abs(target - start)
    if distance == 0:
        if on_progress is not None:
            on_progress(RampProgress(initial, target, 0.0, True))
        return initial

    direction = Decimal("1") if target > start else Decimal("-1")
    started_at = monotonic()
    last_raw = initial.raw
    last_reading = initial

    while True:
        elapsed = max(0.0, monotonic() - started_at)
        travelled = min(
            distance,
            slope * Decimal(str(elapsed)) / Decimal("3600"),
        )
        requested = start + direction * travelled
        complete = travelled >= distance
        if complete:
            requested = target

        reading = last_reading
        # The device quantizes setpoints; avoid retransmitting an unchanged value.
        scale = getattr(generator, "scale", None)
        next_raw = scale.percent_to_raw(requested) if scale is not None else None
        if next_raw is None or next_raw != last_raw or complete:
            reading = generator.set_power_setpoint_percent(requested)
            last_raw = reading.raw
            last_reading = reading

        if on_progress is not None:
            on_progress(RampProgress(reading, target, elapsed, complete))
        if complete:
            return reading
        sleep(update_interval_seconds)
