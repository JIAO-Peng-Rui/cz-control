"""Manual UDC power-feedback controls routed through the existing generator worker."""

from decimal import Decimal, InvalidOperation
from tkinter import ttk
import tkinter as tk

from .typography import SMALL_FONT, SMALL_BOLD_FONT
from .theme import TEAL, RED
from .generator_controls import percent_target


def ramp_values(target,slope,maximum):
    try:target=Decimal(str(target));slope=Decimal(str(slope));maximum=Decimal(str(maximum))
    except (ValueError,InvalidOperation) as error:raise ValueError("Enter numeric target power and slope") from error
    if not all(v.is_finite() for v in (target,slope,maximum)) or not 0<=target<=maximum or slope<=0:
        raise ValueError(f"Target must be 0–{maximum}%; slope must be positive %/hour")
    return target,slope


class CalibrationPower(ttk.Frame):
    def __init__(self,parent,*,on_ramp,on_hold,gate,maximum):
        super().__init__(parent,style="Card.TFrame",padding=(0,10))
        self.on_ramp=on_ramp;self.on_hold=on_hold;self.gate=gate;self.maximum=maximum
        self.columnconfigure(0,weight=1);self.columnconfigure(1,weight=1)
        ttk.Label(self,text="Manual generator · UDC power feedback",style="Card.TLabel",font=SMALL_BOLD_FONT).grid(row=0,column=0,columnspan=2,sticky="w")
        self.metrics=tk.StringVar(value="Waiting for live power")
        ttk.Label(self,textvariable=self.metrics,style="Card.TLabel",font=SMALL_FONT,wraplength=280).grid(row=1,column=0,columnspan=2,sticky="w",pady=6)
        self.target=tk.StringVar(value="0");self.slope=tk.StringVar(value="1")
        for col,(label,variable) in enumerate((("Target power (%)",self.target),("Slope %/hour",self.slope))):
            ttk.Label(self,text=label,style="Card.TLabel",font=SMALL_FONT).grid(row=2,column=col,sticky="w")
            ttk.Entry(self,textvariable=variable,style="Compact.TEntry",width=10).grid(row=3,column=col,sticky="ew",padx=(0,5),pady=4)
        self.manual=tk.BooleanVar(value=False)
        ttk.Checkbutton(self,text="Growth regulation is stopped; use manual power",variable=self.manual).grid(row=5,column=0,columnspan=2,sticky="w",pady=4)
        self.start=ttk.Button(self,text="Confirm ramp…",command=self._ramp,style="Accent.TButton")
        self.start.grid(row=6,column=0,sticky="ew",padx=(0,5))
        self.hold=ttk.Button(self,text="Hold ramp…",command=self._hold)
        self.hold.grid(row=6,column=1,sticky="ew")
        self._gate_message = ""
        self.status=tk.StringVar()
        self.status_label = ttk.Label(self,textvariable=self.status,style="Card.TLabel",font=SMALL_FONT,foreground=TEAL,wraplength=280)
        self.status_label.grid(row=7,column=0,columnspan=2,sticky="w",pady=5)
        ttk.Label(self,text="Uses the existing connection. No automatic output ON/OFF or remote-mode changes. Ramps keep running if this window closes.",
                  style="Muted.TLabel",font=SMALL_FONT,wraplength=280).grid(row=8,column=0,columnspan=2,sticky="w")

    def refresh(self,live):
        generator=live["generator"]
        if generator is None:self.metrics.set("Generator reading unavailable / stale")
        else:
            percent=lambda value:f"{value:.3f}%" if value is not None else "unavailable"
            self.metrics.set(f"Working power {percent(generator.working_control_power_percent)}\n"
                f"Actual power {percent(generator.actual_control_power_percent)} · Target {percent(generator.target_power_percent)}\n"
                f"{generator.operating_state.name} · {generator.remote_label} · {'Ramping' if generator.ramp_active else 'Holding'}")
        reason=self.gate(False)
        self.start.state(["disabled"] if reason or not self.manual.get() else ["!disabled"])
        hold_reason=self.gate(True)
        self.hold.state(["disabled"] if hold_reason else ["!disabled"])
        if reason:
            self.status.set(reason)
        elif self._gate_message and self.status.get() == self._gate_message:
            self.status.set("")
        self._gate_message = reason
        self.status_label.configure(foreground=RED if reason else TEAL)

    def _ramp(self):
        if not self.manual.get():self.status.set("Confirm growth regulation is stopped before taking manual power control");return
        try:
            target,slope=ramp_values(percent_target(self.target.get(),self.maximum),self.slope.get(),self.maximum)
            reason=self.gate(False)
            if reason:raise ValueError(reason)
            accepted=self.on_ramp(target,slope)
            self.status.set("Ramp submitted; watch live feedback for acceptance." if accepted else "Ramp was not submitted")
        except ValueError as error:self.status.set(str(error))

    def _hold(self):
        reason=self.gate(True)
        if reason:self.status.set(reason);return
        self.status.set("Hold submitted; monitoring continues." if self.on_hold() else "Hold was not submitted")
