"""Read recorded trends off the Tk thread, with bounded plotting data."""

from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, ttk

from .backend import SessionBackend, read_recorded_history, read_recording_summary
from .theme import MUTED, RED
from .typography import HEADING_FONT, SMALL_FONT


def power_labels(metadata):
    """Never relabel the ambiguous channels in older recordings as UDC power."""
    identified=metadata.get("session",{}).get("power_signals",{}).get("schema")==2
    return (("Actual power","Working power"),"") if identified else (
        ("Recorded actual","Recorded setpoint"),
        " · Older recording: power scales were not identified; review before reuse")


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
        ttk.Combobox(toolbar,textvariable=self.range,values=("Last hour","Last 24 hours","Entire run"),
                     state="readonly",width=16).pack(side="left")
        ttk.Button(toolbar,text="Open run…",command=self._open).pack(side="right")
        ttk.Button(toolbar,text="Current run",command=self._current).pack(side="right",padx=6)
        self.refresh=ttk.Button(toolbar,text="Refresh",command=self._load);self.refresh.pack(side="right",padx=8)
        self.status=tk.StringVar()
        self.message=ttk.Label(body,textvariable=self.status,style="Panel.TLabel",font=SMALL_FONT,wraplength=900)
        self.message.grid(row=1,column=0,sticky="ew",pady=(0,8))
        self.chart=chart_class(body,title="Recorded process trend",left_unit="generator power (%)",right_unit="balance weight (g)")
        self.chart.grid(row=2,column=0,sticky="nsew")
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
                result=(values,metadata,None)
            except Exception as error:result=(None,None,str(error))
            if not self._closed:self._results.put_nowait(result)
        Thread(target=read,name="cz-history-read",daemon=True).start()

    def _poll(self):
        if self._closed:return
        try:values,metadata,error=self._results.get_nowait()
        except Empty:pass
        else:
            self._busy=False;self.refresh.state(["!disabled"])
            if error:self.status.set(f"Could not read recording: {error}");self.message.configure(foreground=RED)
            else:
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
