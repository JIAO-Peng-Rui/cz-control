"""Landscape calendar export, called off Tk with an immutable planning snapshot."""

import calendar
import os
from pathlib import Path
import tempfile
from threading import Lock

from cz_control.growth_schedule import day_stage_label, month_weeks, stages_on_day
from .theme import BORDER, GROWTH_STAGE_COLORS, MUTED, PANEL, PANEL_2, TEAL, TEXT, TRACK

_FONT_LOCK = Lock()


def export_schedule_pdf(schedule, destination):
    # Lazy imports keep PDF/font initialization out of application startup and Tk.
    from reportlab import __file__ as reportlab_file
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    with _FONT_LOCK:
        if "CZCalendar" not in pdfmetrics.getRegisteredFontNames():
            fonts = Path(reportlab_file).parent / "fonts"
            pdfmetrics.registerFont(TTFont("CZCalendar", str(fonts / "Vera.ttf")))
            pdfmetrics.registerFont(TTFont("CZCalendarBold", str(fonts / "VeraBd.ttf")))
    destination = Path(destination).expanduser().resolve()
    fd, temporary = tempfile.mkstemp(prefix=".cz-calendar-", suffix=".pdf", dir=destination.parent)
    os.close(fd)
    try:
        width, height = landscape(A4)
        pdf = canvas.Canvas(temporary, pagesize=(width, height), pageCompression=1)
        pdf.setTitle("CZ Control - proposed growth calendar")
        pdf.setAuthor("CZ Control")

        def text(x, y, value, size=10, color=TEXT, bold=False, maximum=None):
            font = "CZCalendarBold" if bold else "CZCalendar"
            # Long recipe names cannot draw over adjacent headers.
            if maximum:
                while value and pdfmetrics.stringWidth(value, font, size) > maximum:
                    value = value[:-2].rstrip() + "…"
            pdf.setFont(font, size)
            pdf.setFillColor(HexColor(color))
            pdf.drawString(x, y, value)

        plan = schedule.plan
        for page, month in enumerate(schedule.months, 1):
            text(28, height-32, "Proposed growth calendar", 19, bold=True)
            text(width-215, height-32, f"{month:%B %Y}", 17, TEAL, True)
            text(28, height-51, f"{plan.profile.name}  |  {plan.profile.formula}", 10, maximum=width-56)
            text(28, height-68, f"Crucible {plan.crucible}  |  Fill {plan.effective_fill_percent:.2f}%  |  "
                 f"Charge (equiv.) {plan.charge_mass_g:.3f} g  |  Target crystal {plan.target_mass_g:.3f} g  |  "
                 f"Yield {100*plan.yield_fraction:.1f}%", 9)
            text(28, height-84, f"Start {schedule.start:%d %b %Y %H:%M:%S %Z}  |  "
                 f"Finish {schedule.finish:%d %b %Y %H:%M:%S %Z}  |  Timezone {schedule.timezone_name}", 9)
            text(28, height-99, f"Duration {plan.duration_h:.2f} h ({plan.duration_h/24:.2f} days)  |  "
                 f"Pulling {plan.profile.pulling_speed_mm_h:g} mm/h  |  Rotation {plan.profile.rotation_rpm:g} RPM", 9)
            left, top, bottom = 28, height-124, 166
            cell_width = (width-56)/7
            weeks = month_weeks(month)
            cell_height = (top-bottom)/len(weeks)
            for col, label in enumerate(calendar.day_name):
                text(left+col*cell_width+6, top+8, label, 9, MUTED, True)
            for row, week in enumerate(weeks):
                for col, day in enumerate(week):
                    x, y = left+col*cell_width, top-(row+1)*cell_height
                    pdf.setFillColor(HexColor(PANEL if day.month == month.month else PANEL_2))
                    pdf.setStrokeColor(HexColor(BORDER))
                    pdf.setLineWidth(.5)
                    pdf.rect(x, y, cell_width, cell_height, fill=1, stroke=1)
                    text(x+5, y+cell_height-12, str(day.day), 9,
                         TEXT if day.month == month.month else MUTED, day == schedule.start.date())
                    if day.month != month.month:
                        continue
                    active = stages_on_day(schedule, day)
                    bar_height = min(15, (cell_height-18)/max(1, len(active)))
                    for slot, (index, stage) in enumerate(active):
                        bar_y = y+cell_height-16-(slot+1)*bar_height
                        color = GROWTH_STAGE_COLORS[index % len(GROWTH_STAGE_COLORS)]
                        pdf.setFillColor(HexColor(color))
                        pdf.roundRect(x+3, bar_y, cell_width-6, bar_height-1, 2, fill=1, stroke=0)
                        label = day_stage_label(stage, day)
                        if index == len(schedule.stages)-1 and stage.finish.date() == day:
                            label = f"Tail ends {stage.finish:%H:%M}"
                        text(x+6, bar_y+max(2, (bar_height-8)/2), label,
                             min(8, bar_height-2), PANEL, maximum=cell_width-12)
                    if day == schedule.finish.date() and not active:
                        text(x+5, y+cell_height-28, f"Complete {schedule.finish:%H:%M}", 8, TEAL, True)
            # Exact dates remain readable even when several phases share a day.
            table_top = 146
            columns = (28, 220, 446, width-100)
            pdf.setFillColor(HexColor(TRACK))
            pdf.rect(28, table_top-5, width-56, 18, fill=1, stroke=0)
            for x, label in zip(columns, ("Stage", "Starts (local)", "Finishes (local)", "Hours")):
                text(x+5, table_top, label, 9, bold=True)
            for index, stage in enumerate(schedule.stages):
                y = table_top-23-index*18
                text(columns[0]+5, y, f"{index+1}. {stage.name}", 9,
                     GROWTH_STAGE_COLORS[index % len(GROWTH_STAGE_COLORS)], True, maximum=180)
                text(columns[1]+5, y, f"{stage.start:%d %b %Y %H:%M:%S %Z}", 9)
                text(columns[2]+5, y, f"{stage.finish:%d %b %Y %H:%M:%S %Z}", 9)
                text(columns[3]+5, y, f"{stage.duration_h:.2f}", 9)
            text(28, 35, "Planning estimate only. Start means regulation begins after seed stabilisation; "
                 "preparation, cooling and interruptions are excluded.", 8, MUTED)
            text(28, 22, "This calendar does not schedule equipment operation. Stage colours show the planned growth periods.", 8, MUTED)
            text(width-94, 22, f"{page} / {len(schedule.months)}", 8, MUTED)
            pdf.showPage()
        pdf.save()
        with open(temporary, "rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        return str(destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
