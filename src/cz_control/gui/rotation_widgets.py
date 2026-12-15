"""Illustrate received mean RPM without implying measured angular position."""

import math
import time
import tkinter as tk

from .theme import BLUE, BORDER, MUTED, PANEL_2, TEAL, TEXT
from .typography import SMALL_BOLD_FONT, SMALL_FONT


def rotor_phase(previous,rpm,seconds):
    return (previous+rpm*6*max(0,min(seconds,1)))%360


class RotationIndicator(tk.Canvas):
    def __init__(self,parent,*,background=PANEL_2):
        super().__init__(parent,width=300,height=100,background=background,bd=0,highlightthickness=0)
        self.reading=None;self.live=False;self.received=0.;self.phase=0.;self._last=time.monotonic()
        self.stale_after=5.
        self._timer=None
        self.bind("<Configure>",lambda _event:self.redraw())
        self.bind("<Map>",lambda _event:self.redraw())
        self.bind("<Destroy>",self._destroy)
        self._tick()

    def set_reading(self,reading,received=None):
        self.reading=reading;self.live=True
        self.received=time.monotonic() if received is None else received

    def clear(self):
        self.reading=None;self.live=False
        self.redraw()

    def mark_stale(self):
        self.live=False
        self.redraw()

    def _destroy(self,event):
        if event.widget is self and self._timer is not None:self.after_cancel(self._timer)

    def _tick(self):
        now=time.monotonic()
        if self.live and now-self.received>self.stale_after:self.live=False
        if self.winfo_ismapped():
            if self.reading is not None and self.live:
                self.phase=rotor_phase(self.phase,self.reading.actual_rpm,now-self._last)
            self.redraw()
        self._last=now
        self._timer=self.after(100,self._tick)

    def redraw(self):
        if not self.winfo_ismapped():return
        self.delete("all")
        w,h=self.winfo_width(),self.winfo_height()
        cx,cy,r=45,h/2,30
        color=TEAL if self.live else MUTED
        self.create_oval(cx-r,cy-r,cx+r,cy+r,outline=BORDER,width=2)
        for n in range(4):
            theta=math.radians(self.phase+n*90)
            self.create_line(cx,cy,cx+r*.8*math.cos(theta),cy+r*.8*math.sin(theta),fill=color,width=4)
        self.create_oval(cx-5,cy-5,cx+5,cy+5,fill=color,outline="")
        if self.reading is None:
            self.create_text(90,cy,text="Waiting for rotation…",anchor="w",font=SMALL_FONT,fill=MUTED)
            return
        reading=self.reading
        label=("Last reading" if not self.live else "Zero RPM reported" if reading.actual_rpm==0 else
               "Coasting" if not reading.enabled else "Positive rotation" if reading.actual_rpm>0 else "Negative rotation")
        self.create_text(90,cy-22,text=label,anchor="w",font=SMALL_BOLD_FONT,fill=TEXT)
        extent=max(10,abs(reading.actual_rpm),abs(reading.requested_rpm))
        left,right=90,max(110,w-18)
        self.create_line(left,cy,right,cy,fill=BORDER,width=8)
        self.create_line(left,cy,left+(right-left)*abs(reading.actual_rpm)/extent,cy,fill=color,width=8)
        target=left+(right-left)*abs(reading.requested_rpm)/extent
        self.create_line(target,cy-9,target,cy+9,fill=BLUE,width=2)
        self.create_text(left,cy+14,text="Mean RPM · blue mark = requested",anchor="nw",
                         width=max(100,w-left-12),font=SMALL_FONT,fill=MUTED)
