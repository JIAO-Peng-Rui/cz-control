"""Accessible weight slider with clickable, annotated crucible reference icons."""

import math
import tkinter as tk
from tkinter import ttk

from .theme import BORDER, HOVER, PANEL, PANEL_2, TEAL, TEXT, MUTED
from .typography import SMALL_BOLD_FONT, SMALL_FONT


class CompactWeightRuler(ttk.Frame):
    """The same target and crucible defaults in a shorter, native control."""
    def __init__(self, parent, *, variable, on_crucible):
        super().__init__(parent, style="Card.TFrame")
        self.variable, self.on_crucible = variable, on_crucible
        self.columnconfigure(0, weight=1)
        self.scale = ttk.Scale(self, variable=variable, from_=1, to=300)
        self.scale.grid(row=0, column=0, sticky="ew", padx=(10, 12))
        buttons = ttk.Frame(self, style="Card.TFrame")
        buttons.grid(row=0, column=1)
        self.buttons = []
        for column in range(3):
            button = ttk.Button(buttons)
            button.grid(row=0, column=column, padx=3)
            self.buttons.append(button)

    def set_markers(self, markers, selected):
        low, high = ruler_bounds(markers, float(self.variable.get()))
        self.scale.configure(from_=low, to=high)
        for button, marker in zip(self.buttons, markers):
            button.configure(text=f"{marker.crucible} · {marker.mass_g:.1f} g",
                command=lambda name=marker.crucible: self.on_crucible(name),
                style="WorkspaceActive.TButton" if marker.crucible == selected else "TButton")


def ruler_bounds(markers,current):
    peak=max(marker.mass_g for marker in markers)
    upper=max(peak*1.2,current,1e-6)
    step=10**math.floor(math.log10(upper)) / 4
    lower=min(1.,min(marker.mass_g for marker in markers)*.05)
    return lower,max(step,math.ceil(upper/step)*step)


def weight_position(value,minimum,maximum,width):
    return 38+max(0.,min(1.,(value-minimum)/(maximum-minimum)))*max(1,width-76)


def position_weight(x,minimum,maximum,width):
    fraction=max(0.,min(1.,(x-38)/max(1,width-76)))
    return minimum+fraction*(maximum-minimum)


def marker_positions(markers,minimum,maximum,width):
    """Spread labels if targets cluster; stems still end at their exact masses."""
    positions=[]
    for marker in markers:
        raw=weight_position(marker.mass_g,minimum,maximum,width)
        positions.append(max(raw,38 if not positions else positions[-1]+74))
    if positions and positions[-1]>width-38:
        positions[-1]=width-38
        for index in range(len(positions)-2,-1,-1):
            positions[index]=min(positions[index],positions[index+1]-74)
    return positions


class WeightRuler(tk.Canvas):
    def __init__(self,parent,*,variable,on_crucible):
        super().__init__(parent,height=116,width=1,background=PANEL_2,highlightthickness=1,
            highlightbackground=BORDER,highlightcolor=TEAL,bd=0,takefocus=True)
        self.variable=variable
        self.on_crucible=on_crucible
        self.markers=()
        self.selected=""
        self.minimum,self.maximum=1.,275.
        self._hits=[]
        self._dragging=False
        self._trace=variable.trace_add("write",lambda *_args:self.redraw())
        self.bind("<Configure>",lambda _event:self.redraw())
        self.bind("<ButtonPress-1>",self._press)
        self.bind("<B1-Motion>",self._drag)
        self.bind("<ButtonRelease-1>",lambda _event:setattr(self,"_dragging",False))
        self.bind("<Left>",lambda _event:self._step(-1))
        self.bind("<Right>",lambda _event:self._step(1))
        self.bind("<Home>",lambda _event:self._set(self.minimum))
        self.bind("<End>",lambda _event:self._set(self.maximum))
        self.bind("<Destroy>",self._destroy)

    def set_markers(self,markers,selected):
        self.markers,self.selected=markers,selected
        self.minimum,self.maximum=ruler_bounds(markers,float(self.variable.get()))
        self.redraw()

    def _destroy(self,event):
        if event.widget is self:
            self.variable.trace_remove("write",self._trace)

    def _set(self,weight):
        self.variable.set(max(self.minimum,min(self.maximum,float(weight))))
        return "break"

    def _step(self,amount):
        return self._set(float(self.variable.get())+amount)

    def _press(self,event):
        self.focus_set()
        for a,b,marker in self._hits:
            if a<=event.x<=b and event.y<70:
                self._dragging=False
                self.on_crucible(marker.crucible)
                return "break"
        self._dragging=True
        return self._set(position_weight(event.x,self.minimum,self.maximum,self.winfo_width()))

    def _drag(self,event):
        if self._dragging:
            return self._set(position_weight(event.x,self.minimum,self.maximum,self.winfo_width()))

    def redraw(self):
        self.delete("all")
        self._hits=[]
        w=self.winfo_width()
        if w<240 or not self.markers:return
        y=82
        self.create_line(38,y,w-38,y,fill=BORDER,width=6,capstyle="round")
        tick=10**math.floor(math.log10(self.maximum))
        if self.maximum/tick<4:tick/=2
        for index in range(int(self.maximum/tick)+1):
            value=index*tick
            if value<self.minimum:continue
            x=weight_position(value,self.minimum,self.maximum,w)
            self.create_line(x,y-5,x,y+8,fill=MUTED)
            self.create_text(x,y+23,text=f"{value:g} g",font=SMALL_FONT,fill=MUTED)
        self.create_text(38,y+23,text=f"{self.minimum:g} g",font=SMALL_FONT,fill=MUTED)
        for marker,x in zip(self.markers,marker_positions(self.markers,self.minimum,self.maximum,w)):
            exact=weight_position(marker.mass_g,self.minimum,self.maximum,w)
            active=marker.crucible==self.selected
            self.create_text(x,12,text=marker.crucible,font=SMALL_BOLD_FONT,fill=TEAL if active else TEXT)
            self.create_polygon(x-13,25,x+13,25,x+9,43,x-9,43,
                fill=HOVER if active else PANEL,outline=TEAL if active else MUTED,width=2)
            self.create_line(x-10,32,x+10,32,fill=TEAL,width=2)
            self.create_text(x,58,text=f"{marker.mass_g:.1f} g",font=SMALL_BOLD_FONT,fill=TEXT)
            self.create_line(x,70,exact,y,fill=TEAL,dash=(2,2))
            self._hits.append((x-34,x+34,marker))
        x=weight_position(float(self.variable.get()),self.minimum,self.maximum,w)
        self.create_polygon(x,y-10,x+8,y,x,y+10,x-8,y,fill=TEAL,outline=PANEL,width=1)
