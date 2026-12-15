"""Offline start-time proposals. No instrument, session or recording access."""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .growth_profiles import GrowthPlan


@dataclass(frozen=True)
class ScheduledStage:
    name: str
    start: datetime
    finish: datetime
    duration_h: float


@dataclass(frozen=True)
class GrowthSchedule:
    plan: GrowthPlan
    timezone_name: str
    stages: tuple[ScheduledStage, ...]

    @property
    def start(self):
        return self.stages[0].start

    @property
    def finish(self):
        return self.stages[-1].finish

    @property
    def months(self):
        first = self.start.year * 12 + self.start.month - 1
        last = self.finish.year * 12 + self.finish.month - 1
        return tuple(date(index // 12, index % 12 + 1, 1) for index in range(first, last + 1))


def local_timezone_name():
    """tzlocal maps both Windows zone names and Unix configuration to IANA names."""
    from tzlocal import get_localzone_name
    return get_localzone_name()


def parse_start(date_text, time_text, timezone_name, occurrence="first"):
    """Reject nonexistent wall times and explicitly select a repeated DST hour."""
    try:
        zone = ZoneInfo(timezone_name.strip())
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("Enter a timezone such as Europe/Paris or UTC.") from error
    try:
        day = date.fromisoformat(date_text.strip())
        clock = time.fromisoformat(time_text.strip())
        if clock.tzinfo is not None:
            raise ValueError()
        wall = datetime.combine(day, clock)
    except ValueError as error:
        raise ValueError("Enter the date as YYYY-MM-DD and time as HH:MM or HH:MM:SS.") from error
    candidates = []
    for fold in (0, 1):
        value = wall.replace(tzinfo=zone, fold=fold)
        utc = value.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == wall and utc not in candidates:
            candidates.append(utc)
    if not candidates:
        raise ValueError("This local time does not exist because the clocks move forward. Choose another time.")
    candidates.sort()
    if occurrence not in ("first", "second"):
        raise ValueError("Choose the first or second occurrence of a repeated clock hour.")
    return candidates[-1 if occurrence == "second" else 0].astimezone(zone)


def build_schedule(plan, start, timezone_name):
    if start.tzinfo is None or start.utcoffset() is None:
        raise ValueError("The proposed start must include a timezone.")
    zone = ZoneInfo(timezone_name)
    cursor = start.astimezone(timezone.utc)
    rows = []
    elapsed = 0.
    for stage in plan.stages:
        if not math.isfinite(stage.duration_h) or stage.duration_h <= 0:
            raise ValueError("Stage durations must be finite and positive.")
        elapsed += stage.duration_h
        try:
            finish = start.astimezone(timezone.utc) + timedelta(hours=elapsed)
        except OverflowError as error:
            raise ValueError("This growth plan extends beyond the supported calendar dates.") from error
        rows.append(ScheduledStage(stage.name, cursor.astimezone(zone), finish.astimezone(zone), stage.duration_h))
        cursor = finish
    if not rows:
        raise ValueError("The growth plan contains no stages.")
    result = GrowthSchedule(plan, zone.key, tuple(rows))
    span = (result.finish.year - result.start.year) * 12 + result.finish.month - result.start.month + 1
    if span > 24:
        raise ValueError("The calendar supports plans spanning at most 24 months.")
    return result


def stages_on_day(schedule, day):
    """Half-open day intervals avoid duplicating a stage ending at midnight."""
    zone = ZoneInfo(schedule.timezone_name)
    low = datetime.combine(day, time(), zone).astimezone(timezone.utc)
    high = datetime.combine(day + timedelta(days=1), time(), zone).astimezone(timezone.utc)
    return tuple((index, stage) for index, stage in enumerate(schedule.stages)
                 if stage.start.astimezone(timezone.utc) < high and stage.finish.astimezone(timezone.utc) > low)


def month_weeks(month):
    return calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month)


def day_stage_label(stage, day):
    short = stage.name.split("/")[-1].strip().capitalize()
    if stage.start.date() == day:
        return f"{short} {stage.start:%H:%M}"
    if stage.finish.date() == day:
        return f"{short} ends {stage.finish:%H:%M}"
    return f"{short} continues"
