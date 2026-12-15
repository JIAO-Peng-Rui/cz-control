"""Read recorded trends and cooling trips off the Tk thread."""

from datetime import timezone
import math
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, font, ttk

from .backend import SessionBackend, read_cooling_trips, read_recorded_history, read_recording_summary
from .theme import MUTED, RED
from .typography import BUTTON_FONT, HEADING_FONT, MONO_FONT, SMALL_FONT


def power_labels(metadata):
    """Never relabel the ambiguous channels in older recordings as UDC power."""
    identified=metadata.get("session",{}).get("power_signals",{}).get("schema")==2
    return (("Actual power","Working power"),"") if identified else (
        ("Recorded actual","Recorded setpoint"),
        " · Older recording: power scales were not identified; review before reuse")


def cooling_trip_row(timestamp, data):
    """Only show the prior sample accepted by the worker at the time of the trip."""
    if timestamp.tzinfo is None:
        raise ValueError("The recorded trip time has no time zone.")
    when = timestamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    fault = data["fault"]
    count = fault["count"]
    if (fault["function_number"], fault["fault_number"]) != (519, 50):
        raise ValueError("Unexpected fault code in the cooling trip record.")
    report = "Check" if not count else str(count)
    sample = data.get("previous")
    if not sample:
        return (when, report, "Unavailable", "—", "—", "—", "—", "—")

    def value(number):
        if number is None:
            return "—"
        number = float(number)
        return f"{number:.3f}" if math.isfinite(number) else "—"

    ramping = data.get("ramping")
    state = "Observed" if ramping is None else "Ramping" if ramping else "Holding"
    return (when, report, state, value(sample.get("setpoint_percent")),
            value(sample.get("calculated_power_percent")), value(data.get("working_percent")),
            value(data.get("target_percent")), value(data.get("slope_percent_per_hour")))


def cooling_history(path, start, end):
    events, truncated = read_cooling_trips(path, start_s=start, end_s=end)
    rows = tuple(cooling_trip_row(*event) for event in events)
    if not rows:
        return rows, "No 51950 events recorded in this period. Older versions may lack trip records."
    label = f"Latest {len(rows)} events" if truncated else f"Recorded events · {len(rows)}"
    return rows, f"{label} · Newest first. Check indicates a fault code with a zero fault count."


class RecordingHistory(tk.Toplevel):
    def __init__(self,parent,backend,chart_class,*,path=None):
        super().__init__(parent)
        self.title("Recorded history")
        self.geometry("1000x640");self.minsize(680,400)
        self.transient(parent)
        self.backend=backend;self.path=Path(path) if path is not None else backend.recorder.path;self._busy=False;self._closed=False
        self._results=Queue(maxsize=1)
        body=ttk.Frame(self,style="Panel.TFrame",padding=14);body.pack(fill="both",expand=True)
        body.columnconfigure(0,weight=1);body.rowconfigure(2,weight=1)
        toolbar=ttk.Frame(body,style="Panel.TFrame");toolbar.grid(row=0,column=0,sticky="ew",pady=(0,8))
        ttk.Label(toolbar,text="Recorded history",font=HEADING_FONT,style="Panel.TLabel").pack(side="left",padx=(0,14))
        self.range=tk.StringVar(value="Entire run")
        self.period = ttk.Combobox(toolbar,textvariable=self.range,values=("Last hour","Last 24 hours","Entire run"),
                                   state="readonly",width=16)
        self.period.pack(side="left")
        self.period.bind("<<ComboboxSelected>>", lambda _event: self._load())
        ttk.Button(toolbar,text="Open run…",command=self._open).pack(side="right")
        ttk.Button(toolbar,text="Current run",command=self._current).pack(side="right",padx=6)
        self.refresh=ttk.Button(toolbar,text="Refresh",command=self._load);self.refresh.pack(side="right",padx=8)
        self.status=tk.StringVar()
        self.message=ttk.Label(body,textvariable=self.status,style="Panel.TLabel",font=SMALL_FONT,wraplength=900)
        self.message.grid(row=1,column=0,sticky="ew",pady=(0,8))
        tabs = ttk.Notebook(body)
        tabs.grid(row=2, column=0, sticky="nsew")
        self.chart=chart_class(tabs,title="Recorded process trend",left_unit="generator power (%)",right_unit="balance weight (g)")
        tabs.add(self.chart, text="Process trend")
        trips = ttk.Frame(tabs, style="Panel.TFrame", padding=(8, 10))
        tabs.add(trips, text="Cooling trips · 51950")
        trips.columnconfigure(0, weight=1)
        trips.rowconfigure(1, weight=1)
        self.trip_status = tk.StringVar()
        ttk.Label(trips, textvariable=self.trip_status, style="Panel.TLabel", font=SMALL_FONT,
                  wraplength=620).grid(row=0, column=0, sticky="w", pady=(0, 8))
        headings = ("Time (UTC)", "Faults", "Prior state", "UDC NV %", "Actual %", "Working %", "Target %", "Slope %/h")
        self.trips = ttk.Treeview(trips, columns=headings,
                                  show="headings", selectmode="browse", height=7)
        title_font = font.Font(self, font=BUTTON_FONT)
        cell_font = font.Font(self, font=MONO_FONT)
        examples = {"Time (UTC)": "2000-01-01 00:00:00.000", "Faults": "Check", "Prior state": "Unavailable"}
        for name in headings:
            width = max(title_font.measure(name) + 26, cell_font.measure(examples.get(name, "100.000")) + 16)
            anchor = "w" if name in ("Time (UTC)", "Prior state") else "e"
            self.trips.heading(name, text=name, anchor=anchor)
            self.trips.column(name, anchor=anchor, width=width, minwidth=width)
        self.trips.grid(row=1, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(trips, orient="vertical", command=self.trips.yview)
        vertical.grid(row=1, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(trips, orient="horizontal", command=self.trips.xview)
        horizontal.grid(row=2, column=0, sticky="ew")
        self.trips.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        ttk.Label(trips, style="Panel.TLabel", font=SMALL_FONT, wraplength=620,
                  text="Values are from before the trip. UDC NV is the requested voltage. "
                       "A dash means no valid value was saved.").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.info=tk.StringVar()
        ttk.Label(body,textvariable=self.info,style="Panel.TLabel",wraplength=900,font=SMALL_FONT).grid(
            row=3,column=0,sticky="ew",pady=(8,0))
        self.protocol("WM_DELETE_WINDOW",self._close)
        self.bind("<Escape>",lambda _event:self._close())
        self._timer=self.after(100,self._poll)
        self._load()

    def _open(self):
        if self._busy:return
        path=filedialog.askopenfilename(parent=self,initialdir=str(self.path.parent),title="Open recorded run",
            filetypes=[("CZ recordings","*.sqlite3")])
        if path:self.path=Path(path);self._load()

    def _current(self):
        if self._busy:return
        current=getattr(self.master,"events",None)
        if isinstance(current,SessionBackend):
            self.backend=current;self.path=current.recorder.path;self._load()

    def _load(self):
        if self._busy:return
        self._busy=True;self.refresh.state(["disabled"])
        self.period.state(["disabled"])
        self.trips.delete(*self.trips.get_children())
        self.trip_status.set("Loading recorded trips…")
        self.info.set("")
        self.chart.clear()
        self.status.set(f"Loading {self.path.name}…")
        path=self.path;period=self.range.get()
        def read():
            try:
                metadata=read_recording_summary(path)
                end=metadata["end_s"]
                duration={"Last hour":3600,"Last 24 hours":86400}.get(period,end)
                start=max(0,end-duration)
                values=tuple(read_recorded_history(path,channel,start_s=start,end_s=end,max_points=2000)
                             for channel in ("power_actual","power_setpoint","weight_g"))
                try:
                    trips = cooling_history(path, start, end)
                except Exception as error:
                    trips = ((), f"Could not read cooling trips · {error}")
                result=(values,metadata,trips,None)
            except Exception as error:result=(None,None,None,str(error))
            if not self._closed:self._results.put_nowait(result)
        Thread(target=read,name="cz-history-read",daemon=True).start()

    def _poll(self):
        if self._closed:return
        try:values,metadata,trips,error=self._results.get_nowait()
        except Empty:pass
        else:
            self._busy=False;self.refresh.state(["!disabled"])
            self.period.state(["!disabled"])
            if error:
                self.status.set(f"Could not read recording: {error}")
                self.message.configure(foreground=RED)
                self.trip_status.set("Trip history unavailable.")
            else:
                rows, description = trips
                self.trip_status.set(description)
                for row in rows:
                    self.trips.insert("", "end", values=row)
                self.chart.power_labels,note=power_labels(metadata)
                self.chart.set_series((values[0],values[1]),(values[2],))
                self.status.set(f"{self.path.name} · each curve limited to 2,000 plotted points{note}")
                self.message.configure(foreground=MUTED)
            if metadata:
                health=metadata.get("recording_health",{})
                if self.path==self.backend.recorder.path:
                    live=self.backend.recorder.status
                    health=dict(committed=live.committed,rejected=live.rejected,fault=live.fault)
                state="Closed cleanly" if metadata.get("clean_shutdown") else "Open / not marked cleanly closed"
                mode="Demo" if metadata.get("session",{}).get("simulation") else "Physical"
                self.info.set(f"{mode} · {state} · {health.get('committed',0):,} committed records; "
                              f"{health.get('rejected',0):,} rejected. {health.get('fault','')}\n{self.path}")
        self._timer=self.after(100,self._poll)

    def _close(self):
        self._closed=True
        self.after_cancel(self._timer)
        self.destroy()
