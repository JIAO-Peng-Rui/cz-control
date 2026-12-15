"""Planning dates and PDF generation cannot own or interrupt a live session."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from queue import Queue
from threading import Event, Thread
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from cz_control.growth_profiles import build_growth_plan, load_growth_profiles
from cz_control.growth_schedule import build_schedule, parse_start, stages_on_day
from cz_control.gui.backend import SessionBackend
from cz_control.gui.growth_demo import stage_calendar
from cz_control.gui.growth_workspace import GrowthWorkspace
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent
from cz_control.gui.schedule_pdf import export_schedule_pdf
from cz_control.gui.start_planner import StartPlanner, export_in_background


@pytest.fixture
def plan():
    return build_growth_plan(load_growth_profiles()[0], "40 mm", fill_percent=50)


def test_schedule_matches_existing_stage_calendar_across_year_and_month(plan):
    start = parse_start("2026-12-30", "12:34:56", "Europe/Paris")
    schedule = build_schedule(plan, start, "Europe/Paris")
    existing = stage_calendar(plan, start.astimezone(timezone.utc))
    for stage, (name, begin, end) in zip(schedule.stages, existing):
        assert stage.name == name
        assert stage.start.astimezone(timezone.utc) == begin
        assert stage.finish.astimezone(timezone.utc) == end
    assert schedule.months == (date(2026, 12, 1), date(2027, 1, 1))
    assert schedule.plan is plan


@pytest.mark.parametrize("day", ["2027-03-27", "2027-10-30"])
def test_elapsed_hours_stay_correct_when_clocks_change(plan, day):
    start = parse_start(day, "12:00", "Europe/Paris")
    schedule = build_schedule(plan, start, "Europe/Paris")
    assert schedule.start.utcoffset() != schedule.finish.utcoffset()
    actual = schedule.finish.astimezone(timezone.utc)-schedule.start.astimezone(timezone.utc)
    assert actual.total_seconds()/3600 == pytest.approx(plan.duration_h)
    for stage in schedule.stages:
        assert (stage.finish.astimezone(timezone.utc)-stage.start.astimezone(timezone.utc)).total_seconds()/3600 == pytest.approx(stage.duration_h)
    assert all(a.finish == b.start for a, b in zip(schedule.stages, schedule.stages[1:]))


def test_nonexistent_and_repeated_wall_times_are_handled_explicitly():
    with pytest.raises(ValueError, match="does not exist"):
        parse_start("2027-03-28", "02:30", "Europe/Paris")
    first = parse_start("2027-10-31", "02:30", "Europe/Paris", "first")
    second = parse_start("2027-10-31", "02:30", "Europe/Paris", "second")
    assert second.astimezone(timezone.utc)-first.astimezone(timezone.utc) == timedelta(hours=1)
    assert first.tzname() == "CEST" and second.tzname() == "CET"


@pytest.mark.parametrize("day,clock,zone", [("2026-02-30", "12:00", "UTC"),
    ("2026-12-30", "24:01", "UTC"), ("2026-12-30", "12:00+01:00", "UTC"),
    ("2026-12-30", "12:00", "No/Such_Zone")])
def test_invalid_inputs_do_not_produce_a_schedule(day, clock, zone):
    with pytest.raises(ValueError):
        parse_start(day, clock, zone)


def test_midnight_finish_is_not_drawn_as_growth_on_the_next_day():
    end = datetime(2026, 12, 1, tzinfo=ZoneInfo("Europe/Paris"))
    stage = SimpleNamespace(start=end-timedelta(hours=2), finish=end)
    schedule = SimpleNamespace(timezone_name="Europe/Paris", stages=(stage,))
    assert stages_on_day(schedule, date(2026, 11, 30)) == ((0, stage),)
    assert stages_on_day(schedule, date(2026, 12, 1)) == ()


def test_planner_flushes_latest_fill_edit_before_reading_plan():
    calls = []
    current = object()
    panel = SimpleNamespace(_pending="edit", after_cancel=lambda token: calls.append(token))
    def update():
        panel._pending = None
        panel._plan = current
    panel._update = update
    assert GrowthWorkspace._schedule_plan(panel) is current
    assert calls == ["edit"]


def test_invalid_preview_cannot_export_a_previous_valid_schedule(monkeypatch):
    panel = SimpleNamespace(day=SimpleNamespace(get=lambda:"invalid"),
        clock=SimpleNamespace(get=lambda:"12:00"),zone=SimpleNamespace(get=lambda:"UTC"),
        occurrence=SimpleNamespace(get=lambda:"First occurrence"),schedule=object(),
        feedback=SimpleNamespace(configure=lambda **kw:None), status=SimpleNamespace(set=lambda s:None),
        summary=SimpleNamespace(set=lambda s:None), export_button=SimpleNamespace(state=lambda s:None),
        table=SimpleNamespace(get_children=lambda:(), delete=lambda *args:None),
        days=SimpleNamespace(winfo_children=lambda:()))
    assert StartPlanner._preview(panel) is False
    assert panel.schedule is None


def test_pdf_worker_does_not_block_monitoring_or_advance_the_growth_clock(tmp_path, plan, monkeypatch):
    entered, release = Event(), Event()
    def writer(schedule, path):
        entered.set()
        assert release.wait(3)
        return str(path)
    monkeypatch.setattr("cz_control.gui.schedule_pdf.export_schedule_pdf", writer)
    backend = SessionBackend(tmp_path, temporary=True)
    backend.start()
    now = [0.]
    run = backend.start_growth_demo(plan, clock=lambda:now[0])
    results = Queue(maxsize=1)
    schedule = build_schedule(plan, parse_start("2026-12-01", "12:00", "UTC"), "UTC")
    thread = Thread(target=export_in_background, args=(schedule, tmp_path/"plan.pdf", results))
    thread.start()
    try:
        assert entered.wait(3)
        for i in range(10):
            now[0] = i
            backend.put(DeviceEvent.now("balance", "reading", BalanceSnapshot(Decimal(245), "g", True)))
        assert len(backend.history("weight_g")) == 10
        assert backend.growth_demo is run
        assert run.elapsed_h == 9
        assert results.empty()
    finally:
        release.set()
        thread.join(3)
        backend.close()
    assert results.get_nowait() == (True, str(tmp_path/"plan.pdf"))


def test_export_has_landscape_pages_for_all_months_and_embedded_fonts(tmp_path, plan):
    schedule = build_schedule(plan, parse_start("2026-12-30", "12:00", "Europe/Paris"), "Europe/Paris")
    path = tmp_path/"calendar.pdf"
    export_schedule_pdf(schedule, path)
    data = path.read_bytes()
    assert data.startswith(b"%PDF-") and data.endswith(b"%%EOF\n")
    assert b"/Subtype /TrueType" in data
    assert b"/Count 2" in data
    import re
    boxes = re.findall(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)", data)
    assert len(boxes) == 2
    assert all(float(w)>float(h) for w, h in boxes)


def test_failed_pdf_write_preserves_previous_file_and_removes_temporary(tmp_path, plan, monkeypatch):
    from reportlab.pdfgen import canvas
    path = tmp_path/"calendar.pdf"
    path.write_bytes(b"previous export")
    def fail(_self):
        raise OSError("disk failure")
    monkeypatch.setattr(canvas.Canvas, "save", fail)
    schedule = build_schedule(plan, parse_start("2026-12-01", "12:00", "UTC"), "UTC")
    with pytest.raises(OSError, match="disk failure"):
        export_schedule_pdf(schedule, path)
    assert path.read_bytes() == b"previous export"
    assert list(tmp_path.iterdir()) == [path]
