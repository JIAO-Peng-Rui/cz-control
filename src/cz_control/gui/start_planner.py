"""Non-modal start-date planning; never starts or alters an active growth run."""

import calendar
from datetime import datetime
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from zoneinfo import ZoneInfo

from cz_control.growth_schedule import (
    build_schedule, day_stage_label, local_timezone_name, month_weeks, parse_start, stages_on_day,
)
from .theme import BORDER, GROWTH_STAGE_COLORS, MUTED, PANEL, PANEL_2, RED, TEXT
from .typography import HEADING_FONT, SMALL_BOLD_FONT, SMALL_FONT


def export_in_background(schedule, destination, results):
    """Only Python data crosses this boundary; the worker never calls Tk."""
    try:
        from .schedule_pdf import export_schedule_pdf
        result = (True, export_schedule_pdf(schedule, destination))
    except Exception as error:
        result = (False, str(error))
    results.put_nowait(result)


class StartPlanner(tk.Toplevel):
    def __init__(self, parent, plan_provider):
        super().__init__(parent)
        self.title("Plan growth start time")
        self.transient(parent.winfo_toplevel())
        self.minsize(900, 700)
        self._plan_provider = plan_provider
        self._results = Queue(maxsize=1)
        self._timer = None
        self._exporting = False
        self.schedule = None
        self.month = None
        body = ttk.Frame(self, style="Panel.TFrame", padding=16)
        body.pack(fill="both", expand=True)
        # Reserve the timetable and actions before the expandable month view,
        # so resizing cannot push Export/Close below the bottom of the window.
        footer = ttk.Frame(body, style="Panel.TFrame")
        footer.pack(side="bottom", fill="x")
        ttk.Label(body, text="Choose a growth start time", style="Panel.TLabel", font=HEADING_FONT).pack(anchor="w")
        ttk.Label(body, text="Start means regulation begins after seed stabilisation. This is a planning preview; "
                  "it does not start, stop or schedule equipment.", style="Panel.TLabel", font=SMALL_FONT,
                  wraplength=830).pack(anchor="w", pady=(5, 10))
        form = ttk.Frame(body, style="Panel.TFrame")
        form.pack(fill="x")
        try:
            zone = local_timezone_name()
            now = datetime.now(ZoneInfo(zone))
        except Exception:
            # Explicitly labelled fallback, never silently assume a local offset.
            zone = "UTC"
            now = datetime.now(ZoneInfo(zone))
        self.day = tk.StringVar(self, value=f"{now:%Y-%m-%d}")
        self.clock = tk.StringVar(self, value=f"{now:%H:%M}")
        self.zone = tk.StringVar(self, value=zone)
        self.occurrence = tk.StringVar(self, value="First occurrence")
        for col, (label, variable, width) in enumerate((("Date (YYYY-MM-DD)", self.day, 13),
                ("Time (24 h)", self.clock, 10), ("Timezone", self.zone, 22))):
            ttk.Label(form, text=label, style="Panel.TLabel", font=SMALL_FONT).grid(row=0, column=col, sticky="w")
            ttk.Entry(form, textvariable=variable, width=width, style="Compact.TEntry").grid(
                row=1, column=col, sticky="ew", padx=(0, 8))
        ttk.Button(form, text="Preview", command=self._preview).grid(row=1, column=3, sticky="ew")
        dst = ttk.Frame(body, style="Panel.TFrame")
        dst.pack(fill="x", pady=(6, 0))
        ttk.Label(dst, text="If clocks repeat an hour:", style="Panel.TLabel", font=SMALL_FONT).pack(side="left")
        ttk.Combobox(dst, textvariable=self.occurrence, values=("First occurrence", "Second occurrence"),
                     state="readonly", width=19, style="Compact.TCombobox").pack(side="left", padx=8)
        self.summary = tk.StringVar(self)
        ttk.Label(body, textvariable=self.summary, style="Panel.TLabel", font=SMALL_BOLD_FONT,
                  wraplength=830).pack(anchor="w", pady=(10, 4))
        bar = ttk.Frame(body, style="Panel.TFrame")
        bar.pack(fill="x", pady=(4, 6))
        ttk.Button(bar, text="‹", width=3, command=lambda: self._shift(-1)).pack(side="left")
        self.month_label = tk.StringVar(self)
        ttk.Label(bar, textvariable=self.month_label, style="Panel.TLabel", font=SMALL_BOLD_FONT).pack(side="left", expand=True)
        ttk.Button(bar, text="›", width=3, command=lambda: self._shift(1)).pack(side="right")
        self.days = ttk.Frame(body, style="Panel.TFrame")
        self.days.pack(fill="both", expand=True)
        self.table = ttk.Treeview(footer, style="Calendar.Treeview", columns=("stage", "start", "finish", "hours"), show="headings", height=4)
        for key, title, width in (("stage", "Stage", 155), ("start", "Starts (local)", 240),
                ("finish", "Finishes (local)", 240), ("hours", "Hours", 75)):
            self.table.heading(key, text=title)
            self.table.column(key, width=width, minwidth=width, anchor="w")
        self.table.pack(fill="x", pady=(10, 4))
        self.status = tk.StringVar(self)
        self.feedback = ttk.Label(footer, textvariable=self.status, style="Panel.TLabel", font=SMALL_FONT,
                                  wraplength=830)
        self.feedback.pack(anchor="w", pady=5)
        buttons = ttk.Frame(footer, style="Panel.TFrame")
        buttons.pack(fill="x", pady=(5, 0))
        ttk.Button(buttons, text="Close", command=self._close).pack(side="right")
        self.export_button = ttk.Button(buttons, text="Export landscape PDF…", style="Accent.TButton", command=self._export)
        self.export_button.pack(side="right", padx=8)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _event: self._close())
        self.bind("<Return>", lambda _event: self._preview())
        self._preview()
        self._timer = self.after(100, self._poll)

    def _preview(self):
        try:
            start = parse_start(self.day.get(), self.clock.get(), self.zone.get(),
                                "second" if self.occurrence.get() == "Second occurrence" else "first")
            plan = self._plan_provider()
            schedule = build_schedule(plan, start, self.zone.get().strip())
        except (ValueError, OverflowError) as error:
            self.status.set(str(error))
            self.feedback.configure(foreground=RED)
            # Never export a stale valid preview after an invalid edit.
            self.schedule = None
            self.export_button.state(["disabled"])
            self.summary.set("Invalid start time or growth settings - update the values and preview again.")
            self.table.delete(*self.table.get_children())
            for widget in self.days.winfo_children():
                widget.destroy()
            return False
        self.schedule = schedule
        self.month = schedule.start.date().replace(day=1)
        self.summary.set(f"{plan.profile.formula} · {plan.crucible} crucible · {plan.target_mass_g:.3f} g crystal · "
                         f"{plan.duration_h:.2f} h\nFinish: {schedule.finish:%a %d %b %Y %H:%M:%S %Z} · "
                         f"{schedule.timezone_name}")
        self.table.delete(*self.table.get_children())
        for index, stage in enumerate(schedule.stages):
            tag = f"stage-{index}"
            self.table.tag_configure(tag, foreground=GROWTH_STAGE_COLORS[index % len(GROWTH_STAGE_COLORS)])
            self.table.insert("", "end", tags=(tag,), values=(stage.name,
                f"{stage.start:%d %b %Y %H:%M:%S %Z}", f"{stage.finish:%d %b %Y %H:%M:%S %Z}", f"{stage.duration_h:.2f}"))
        self._draw()
        if not self._exporting:
            self.export_button.state(["!disabled"])
            self.status.set("Preview uses the current growth settings. PDF includes each month touched by the plan. "
                            "Preparation, cooling and interruptions are excluded.")
            self.feedback.configure(foreground=MUTED)
        return True

    def _shift(self, delta):
        if self.schedule is None:
            return
        index = self.month.year*12+self.month.month-1+delta
        if not 12 <= index < 9999*12:
            return
        from datetime import date
        self.month = date(index//12, index%12+1, 1)
        self._draw()

    def _draw(self):
        for widget in self.days.winfo_children():
            widget.destroy()
        self.month_label.set(f"{self.month:%B %Y}")
        for col, label in enumerate(calendar.day_abbr):
            self.days.columnconfigure(col, weight=1, uniform="days")
            tk.Label(self.days, text=label, bg=PANEL, fg=MUTED, font=SMALL_BOLD_FONT).grid(row=0, column=col, sticky="ew")
        weeks = month_weeks(self.month)
        for row in range(1, 7):
            self.days.rowconfigure(row, weight=1 if row <= len(weeks) else 0)
        for row, week in enumerate(weeks, 1):
            self.days.rowconfigure(row, weight=1)
            for col, day in enumerate(week):
                cell = tk.Frame(self.days, bg=PANEL_2, highlightthickness=1, highlightbackground=BORDER)
                cell.grid(row=row, column=col, sticky="nsew", padx=1, pady=1)
                tk.Label(cell, text=str(day.day), bg=PANEL_2, font=SMALL_FONT,
                         fg=TEXT if day.month == self.month.month else MUTED).pack(anchor="w", padx=3)
                if day.month != self.month.month:
                    continue
                for index, stage in stages_on_day(self.schedule, day):
                    tk.Label(cell, text=day_stage_label(stage, day), fg=PANEL,
                        bg=GROWTH_STAGE_COLORS[index % len(GROWTH_STAGE_COLORS)], font=SMALL_FONT,
                        padx=3, pady=1).pack(fill="x", padx=2, pady=(0, 2))
                if day == self.schedule.finish.date():
                    tk.Label(cell, text=f"Finish {self.schedule.finish:%H:%M}", bg=PANEL_2, fg=MUTED,
                             font=SMALL_BOLD_FONT).pack(anchor="w", padx=3)

    def _export(self):
        if self._exporting or not self._preview():
            return
        path = filedialog.asksaveasfilename(parent=self, title="Export proposed growth calendar",
            initialfile=f"growth-calendar-{self.schedule.start:%Y%m%d-%H%M}.pdf",
            defaultextension=".pdf", filetypes=[("PDF calendar", "*.pdf")])
        if not path:
            return
        self._exporting = True
        self.export_button.state(["disabled"])
        self.status.set("Creating landscape PDF… Monitoring and control continue normally.")
        self.feedback.configure(foreground=MUTED)
        Thread(target=export_in_background, args=(self.schedule, path, self._results),
               name="growth-calendar-export", daemon=True).start()

    def _poll(self):
        try:
            success, result = self._results.get_nowait()
        except Empty:
            pass
        else:
            self._exporting = False
            self.export_button.state(["!disabled"] if self.schedule is not None else ["disabled"])
            self.feedback.configure(foreground=MUTED if success else RED)
            self.status.set(f"PDF saved: {result}" if success else f"PDF export failed: {result}")
            if not success:
                messagebox.showerror("Calendar PDF export", result, parent=self)
        self._timer = self.after(100, self._poll)

    def _close(self):
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        # An export already in progress owns only its snapshot and output file.
        # Closing this presentation window cannot cancel instrument operations.
        self.destroy()
