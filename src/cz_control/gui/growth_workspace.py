"""Persistent, offline geometry planner; never owns instruments or timers."""

import json
import math
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from cz_control.crucibles import CRUCIBLES, default_fill_percent
from cz_control.growth_profiles import (
    DEFAULT_YIELD, build_growth_plan, finite_number, load_growth_profiles, plan_from_document,
    build_growth_plan_for_mass, default_weight_markers,
)
from .planning_help import show_planning_help
from .theme import BORDER, MUTED, PANEL_2, PROFILE_STAGE_COLORS, RED, TEAL, TEXT
from .typography import (BUTTON_FONT, COMPACT_METRIC_FONT, ENTRY_FONT, HEADING_FONT, MONO_FONT,
                         SMALL_BOLD_FONT, SMALL_FONT, text_width)
from .weight_ruler import WeightRuler, CompactWeightRuler
from .growth_demo import DemoGrowthRun, validate_trial_name
from .growth_display import RoundStart


def batch_planning_inputs(result, profile, crucible):
    """Copy a calculated host-equivalent charge, including its process factor once."""
    if result is None:
        raise ValueError("Calculate a batch in Material prep first.")
    if result.get("crystal_formula") != profile.formula:
        raise ValueError(f"Select a Material prep batch for {profile.formula}.")
    if result.get("crucible"):
        crucible = f"{result['crucible']['diameter_mm']} mm"
    default_fill_percent(crucible)
    density = finite_number(result.get("density_g_cm3") or profile.density_g_cm3, "density")
    mass = finite_number(result["target_crystal_mass_g"], "equivalent charge mass")
    if density <= 0 or mass <= 0:
        raise ValueError("Materials charge mass and density must be positive.")
    fill = mass/density/float(CRUCIBLES[crucible])*100
    if fill > 100 + 1e-9:
        raise ValueError("This Material prep batch exceeds the selected crucible's equivalent capacity.")
    return dict(crucible=crucible, fill_percent=min(100,fill), density_g_cm3=density, mass_factor=1.)


def spaced_labels(desired, low, high, gap):
    """Keep stage labels apart even when the planned crystal is very small."""
    positions=[]
    for value in desired:
        positions.append(max(value, low if not positions else positions[-1]+gap))
    if positions and positions[-1] > high:
        positions[-1]=high
        for i in range(len(positions)-2,-1,-1):
            positions[i]=min(positions[i],positions[i+1]-gap)
    return positions


class ProfilePreview(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, background=PANEL_2, width=480, height=330, bd=0, highlightthickness=0)
        self.plan=None
        self.bind("<Configure>", lambda _event: self.redraw())

    def set_plan(self, plan):
        self.plan=plan
        self.redraw()

    def redraw(self):
        self.delete("all")
        w,h=self.winfo_width(),self.winfo_height()
        if w <= 1 or h <= 1:
            return
        if self.plan is None:
            self.create_text(w/2,h/2,text="Enter valid planning values",font=SMALL_FONT,fill=MUTED)
            return
        if w < 400 or h < 200:
            self.create_text(w/2,h/2,text="Enlarge the window to view the profile",font=SMALL_FONT,fill=MUTED)
            return
        plan=self.plan
        profile=plan.profile
        reference=profile.stages(float(plan.crucible.split()[0])/profile.reference_crucible_diameter_mm)
        # Fixed viewport across slider movement: the crystal visibly grows/shrinks.
        maximum_scale=(float(CRUCIBLES[plan.crucible])*plan.yield_fraction/profile.volume_ml)**(1/3)
        maximum_stages=profile.stages(maximum_scale)
        max_length=max(sum(s.length_mm for s in maximum_stages),sum(s.length_mm for s in reference))
        max_diameter=max(maximum_stages[2].start_diameter_mm,reference[2].start_diameter_mm)
        scale=min((h-78)/max_length,(w-300)/max_diameter)
        cx,top=80+max_diameter*scale/2,28
        label_x=cx+max_diameter*scale/2+32
        self.create_line(cx,top-8,cx,top+max_length*scale+5,fill=BORDER,dash=(4,4))
        # Saved profile is a comparison outline, not another active process.
        points=[];z=0
        for stage in reference:
            if not points:
                points.append((stage.start_diameter_mm/2,z))
            z+=stage.length_mm
            points.append((stage.end_diameter_mm/2,z))
        outline=[(cx-x*scale,top+y*scale) for x,y in points]
        outline += [(cx+x*scale,top+y*scale) for x,y in reversed(points)]
        ends=[];midpoints=[];z=0
        for index,stage in enumerate(plan.stages):
            a,b=stage.start_diameter_mm/2*scale,stage.end_diameter_mm/2*scale
            y0,y1=top+z*scale,top+(z+stage.length_mm)*scale
            self.create_polygon(cx-a,y0,cx+a,y0,cx+b,y1,cx-b,y1,
                fill=PROFILE_STAGE_COLORS[index],outline=TEAL,width=2)
            midpoints.append((y0+y1)/2)
            ends.append((y1,b))
            z+=stage.length_mm
        # Draw the comparison last so a larger selected crystal cannot cover it.
        self.create_polygon(*[p for pair in outline for p in pair],fill="",outline=MUTED,dash=(4,4),width=2)
        ys=spaced_labels(midpoints,39,h-57,min(49,(h-96)/3))
        for index,(stage,y,mid) in enumerate(zip(plan.stages,ys,midpoints)):
            radius=(stage.start_diameter_mm+stage.end_diameter_mm)/4*scale
            self.create_line(cx+radius+3,mid,label_x-8,y,fill=BORDER)
            angle=(f" · {profile.shoulder_half_angle_deg:g}°" if index==1 else
                   f" · {profile.tail_half_angle_deg:g}°" if index==3 else "")
            self.create_text(label_x,y-13,text=stage.name+angle,anchor="w",font=SMALL_BOLD_FONT,fill=TEXT)
            self.create_text(label_x,y+6,text=f"{stage.length_mm:.2f} mm · {stage.duration_h:.2f} h",
                             anchor="w",font=SMALL_FONT,fill=MUTED)
        self.create_text(cx,top-12,text=f"Body Ø {plan.stages[2].start_diameter_mm:.2f} mm",
                         font=SMALL_BOLD_FONT,fill=TEAL)
        self.create_text(w/2,h-31,text=f"Total length {z:.2f} mm · half-angles to vertical",
                         font=SMALL_FONT,fill=MUTED)
        self.create_text(w/2,h-12,text="Dashed: saved profile at selected crucible size",
                         font=SMALL_FONT,fill=MUTED)


class GrowthWorkspace(ttk.Frame):
    def __init__(self,parent,*,materials_result=lambda:None,on_start=None,on_trial=None,compact=False):
        super().__init__(parent,style="Panel.TFrame",padding=8 if compact else 14)
        self.compact=compact
        self.columnconfigure(1,weight=1)
        self.columnconfigure(0,minsize=300)
        self.rowconfigure(2,weight=1)
        self._materials_result=materials_result
        self._profiles={p.name:p for p in load_growth_profiles()}
        self._plan=None
        self._pending=None
        self._loading=False
        self._target_from_fill=False
        self._yield_dialog=None
        self._start_dialog=None
        self._plan_dialog=None
        self._on_start=on_start
        self._demo_available=False
        self.recipe=tk.StringVar(value=next(iter(self._profiles)))
        defaults=dict(crucible="50 mm",fill_percent="70",yield_fraction=DEFAULT_YIELD,density_g_cm3="6.06")
        self.fields={key:tk.StringVar(value=value) for key,value in defaults.items()}
        initial=build_growth_plan(next(iter(self._profiles.values())))
        self.target_weight=tk.DoubleVar(value=initial.target_mass_g)

        toolbar=ttk.Frame(self,style="Panel.TFrame")
        toolbar.grid(row=0,column=0,columnspan=2,sticky="ew",pady=(0,6 if compact else 10))
        toolbar.columnconfigure(1,weight=1)
        ttk.Label(toolbar,text="Growth geometry",font=HEADING_FONT,style="Panel.TLabel").grid(row=0,column=0,padx=(0,12))
        self.selector=ttk.Combobox(toolbar,textvariable=self.recipe,values=tuple(self._profiles),state="readonly",width=24)
        self.selector.grid(row=0,column=1,sticky="ew")
        self.selector.bind("<<ComboboxSelected>>",self._choose_recipe)
        for column,(label,command) in enumerate((("?",lambda:show_planning_help(self)),
                ("Load plan…",self._load),("Save plan…",self._save)),2):
            button=ttk.Button(toolbar,text=label,command=command,**({"width":3,"style":"Help.TButton"} if label=="?" else {}))
            button.grid(row=0,column=column,padx=(7,0))
            if label=="Save plan…":self.save_button=button
        if on_trial:
            ttk.Button(toolbar,text="Trial / Calibrate…" if compact else "Trial record / Calibrate…",command=on_trial).grid(row=0,column=5,padx=(7,0))

        weight_panel=ttk.Frame(self,style="Card.TFrame",padding=(6,4))
        weight_panel.grid(row=1,column=0,columnspan=2,sticky="ew",pady=(0,8))
        weight_panel.columnconfigure(0,weight=1)
        self.weight_label=tk.StringVar()
        ttk.Label(weight_panel,textvariable=self.weight_label,style="Card.TLabel",font=SMALL_BOLD_FONT).grid(
            row=0,column=0,sticky="w",padx=10)
        self.ruler=(CompactWeightRuler if compact else WeightRuler)(weight_panel,variable=self.target_weight,on_crucible=self._select_marker)
        self.ruler.grid(row=1,column=0,sticky="ew")

        settings_panel=ttk.Notebook(self) if compact else ttk.Frame(self,style="Card.TFrame")
        settings_panel.grid(row=2,column=0,sticky="nsew",padx=(0,12))
        settings=ttk.Frame(settings_panel,style="Card.TFrame",padding=6 if compact else 12)
        if compact:
            settings_panel.add(settings,text="Charge")
        else:
            settings.pack(fill="both",expand=True)
        settings.columnconfigure(1,weight=1)
        ttk.Label(settings,text="Charge and yield",style="Section.TLabel").grid(row=0,column=0,columnspan=2,sticky="w",pady=(0,8))
        for row,(key,label) in enumerate((("crucible","Crucible"),("fill_percent","Charge fill (%)"),
                 ("yield_fraction","Yield (fraction)"),("density_g_cm3","Density (g/cm³)")),1):
            ttk.Label(settings,text=label,style="Card.TLabel",font=SMALL_FONT).grid(row=row,column=0,sticky="w",padx=(0,8),pady=2 if compact else 4)
            if key=="yield_fraction":
                widget=ttk.Frame(settings,style="Card.TFrame")
                widget.columnconfigure(0,weight=1)
                self.yield_display=ttk.Entry(widget,textvariable=self.fields[key],width=9,
                                             style="Compact.Locked.TEntry",state="readonly")
                self.yield_display.grid(row=0,column=0,sticky="ew")
                ttk.Button(widget,text="Change…",command=self._change_yield,width=8).grid(row=0,column=1,padx=(5,0))
            else:
                widget=(ttk.Combobox(settings,textvariable=self.fields[key],values=tuple(CRUCIBLES),state="readonly",width=12,
                                 style="Compact.TCombobox") if key=="crucible" else
                    ttk.Entry(settings,textvariable=self.fields[key],width=12,style="Compact.TEntry"))
            widget.grid(row=row,column=1,sticky="ew",pady=2 if compact else 4)
            if key=="crucible":widget.bind("<<ComboboxSelected>>",self._choose_crucible)
        ttk.Button(settings,text="Reset",command=self._reset_weight).grid(
            row=5,column=0,sticky="ew",padx=(0,5),pady=(10,5))
        ttk.Button(settings,text="Reference shape",command=self._use_reference_profile).grid(
            row=5,column=1,sticky="ew",pady=(10,5))
        ttk.Button(settings,text="Use Material prep batch",command=self._import_materials).grid(
            row=6,column=0,columnspan=2,sticky="ew",pady=(0,8))
        self.charge=tk.StringVar();self.target=tk.StringVar();self.details=tk.StringVar()
        for row,title,variable in ((7,"Charge (equiv.)",self.charge),(8,"Grown crystal",self.target)):
            ttk.Label(settings,text=title,style="Card.TLabel",font=SMALL_FONT).grid(row=row,column=0,sticky="w")
            ttk.Label(settings,textvariable=variable,style="Card.TLabel",font=COMPACT_METRIC_FONT,width=11).grid(
                row=row,column=1,sticky="e",pady=5)
        detail=tk.Label(settings,textvariable=self.details,background=PANEL_2,foreground=MUTED,
                        font=SMALL_FONT,justify="left",anchor="nw",width=1,height=4,wraplength=280)
        if compact:
            ttk.Button(settings,text="Plan details…",command=lambda:messagebox.showinfo(
                "Plan details",self.details.get(),parent=self)).grid(row=9,column=0,columnspan=2,sticky="ew",pady=(6,0))
        else:
            detail.grid(row=9,column=0,columnspan=2,sticky="ew",pady=(6,0))
        settings.bind("<Configure>",lambda event:detail.configure(wraplength=max(180,event.width-24)))

        output=ttk.Frame(self,style="Card.TFrame",padding=10)
        output.grid(row=2,column=1,sticky="nsew")
        output.columnconfigure(0,weight=1);output.rowconfigure(1,weight=1)
        self.summary=tk.StringVar()
        ttk.Label(output,textvariable=self.summary,style="Card.TLabel",font=SMALL_BOLD_FONT).grid(row=0,column=0,sticky="w")
        preview_tabs=ttk.Notebook(output) if compact else None
        if compact:
            preview_tabs.grid(row=1,column=0,sticky="nsew")
        preview_area=ttk.Frame(preview_tabs if compact else output,style="Card.TFrame")
        if compact:
            preview_tabs.add(preview_area,text="Crystal profile")
        else:
            preview_area.grid(row=1,column=0,sticky="nsew")
        preview_area.columnconfigure(0,weight=1);preview_area.rowconfigure(0,weight=1)
        self.preview=ProfilePreview(preview_area)
        self.preview.grid(row=0,column=0,sticky="nsew")
        # Span the full output height, including the stage table. Keeping these
        # controls inside the shorter preview row caused pack to clip entries.
        start_area=ttk.Frame(settings_panel if compact else output,style="Card.TFrame",padding=6 if compact else 12)
        if compact:
            settings_panel.add(start_area,text="Start & timing")
        else:
            start_area.grid(row=0,column=1,rowspan=3,sticky="ns",padx=(8,0))
        self.start_button=RoundStart(start_area,self._start)
        self.start_button.pack(pady=(6,8))
        ttk.Button(start_area,text="Plan start time…",command=self._plan_start_time).pack(pady=(0,10))
        ttk.Label(start_area,text="Seed / melt connection stable?",style="Card.TLabel",font=SMALL_BOLD_FONT).pack()
        ttk.Label(start_area,text="Confirm the target weight and\nseed stabilisation before starting.",style="Muted.TLabel",
                  font=SMALL_FONT,justify="center").pack(pady=6)
        ttk.Label(start_area,text="Demo scenario",style="Card.TLabel").pack(pady=(10,4))
        self.demo_scenario=tk.StringVar(value=DemoGrowthRun.SCENARIOS[0])
        self.scenario_selector=ttk.Combobox(start_area,textvariable=self.demo_scenario,values=DemoGrowthRun.SCENARIOS,
                                          style="Compact.TCombobox",font=ENTRY_FONT,state="readonly",width=18)
        self.scenario_selector.pack(fill="x",pady=(0,6))
        if not compact:
            ttk.Label(start_area,text="Playback: 3600× by default\n1 real second = 1 growth hour",style="Muted.TLabel",
                      font=SMALL_FONT,justify="center").pack(pady=10)
        self.start_note=tk.StringVar(value="Demo only · no controller")
        ttk.Label(start_area,textvariable=self.start_note,style="Muted.TLabel",font=SMALL_FONT,wraplength=230,justify="center").pack()
        table_parent=ttk.Frame(preview_tabs,style="Card.TFrame") if compact else output
        if compact:
            preview_tabs.add(table_parent,text="Stage table")
            table_parent.columnconfigure(0,weight=1)
            table_parent.rowconfigure(0,weight=1)
        self.table=ttk.Treeview(table_parent,columns=("stage","diameter","length","hours","end","mass"),
            show="headings",height=4,selectmode="none")
        # Share the table's unchanged 610 px request in proportion to the
        # measured text. Fixed pixel widths gave the stage names and the
        # diameter heading too little room at Windows text sizes.
        columns=(("stage","Stage","Tête / shoulder"),("diameter","Ø start/end mm","25.44 → 25.44"),
                 ("length","Length mm","121.37"),("hours","Hours","1173.81"),
                 ("end","End h","1173.81"),("mass","Mass g","1171.202"))
        needed=[max(text_width(self,title,BUTTON_FONT)+22,text_width(self,sample,MONO_FONT)+14)
                for _key,title,sample in columns]
        for (key,title,_sample),width in zip(columns,needed):
            self.table.heading(key,text=title)
            self.table.column(key,width=round(width*610/sum(needed)),minwidth=75,stretch=True,
                              anchor="w" if key=="stage" else "e")
        self.table.grid(row=0 if compact else 2,column=0,sticky="nsew" if compact else "ew",pady=(6,0))
        self.status=tk.StringVar()
        status=tk.Label(self,textvariable=self.status,background="white",foreground=MUTED,
                        font=SMALL_FONT,justify="left",anchor="nw",height=2 if compact else 3,width=1,wraplength=1100)
        status.grid(row=3,column=0,columnspan=2,sticky="ew",pady=(8,0))
        self._status_label=status
        self.bind("<Configure>",lambda event:status.configure(wraplength=max(300,event.width-28)))
        self._bind_plan_inputs()
        self._update()

    def set_demo_available(self,available):
        self._demo_available=available
        self.start_note.set("Demo only · no equipment commands" if available else "Physical regulation is not implemented. Switch to Demo to test this workflow.")
        self.start_button.set_enabled(available and self._plan is not None)

    def _schedule_plan(self):
        """Flush planner edits only; never read devices or change the session."""
        if self._pending is not None:self.after_cancel(self._pending)
        self._update()
        if self._plan is None:raise ValueError("Enter valid growth settings before planning a start time.")
        return self._plan

    def _plan_start_time(self):
        if self._plan_dialog is not None and self._plan_dialog.winfo_exists():
            self._plan_dialog.lift();return
        try:self._schedule_plan()
        except ValueError as error:
            messagebox.showerror("Plan start time",str(error),parent=self);return
        from .start_planner import StartPlanner
        self._plan_dialog=StartPlanner(self,self._schedule_plan)

    def _start(self):
        if not self._demo_available:return
        if self._start_dialog is not None and self._start_dialog.winfo_exists():
            self._start_dialog.lift();return
        if self._pending is not None:self.after_cancel(self._pending)
        self._update()
        if self._plan is None:return
        plan=self._plan
        scenario=self.demo_scenario.get()
        dialog=tk.Toplevel(self);self._start_dialog=dialog
        dialog.title("Name and confirm growth trial");dialog.transient(self.winfo_toplevel())
        dialog.resizable(False,False)
        body=ttk.Frame(dialog,style="Panel.TFrame",padding=18);body.pack(fill="both",expand=True)
        ttk.Label(body,text="Growth trial name",style="Panel.TLabel",font=HEADING_FONT).pack(anchor="w")
        name=tk.StringVar(value=f"{plan.profile.formula}_{datetime.now():%Y%m%d_%H%M}")
        entry=ttk.Entry(body,textvariable=name,width=36);entry.pack(fill="x",pady=(10,6))
        ttk.Label(body,text="Used to identify the trial and its future mass/power logs. Demo data remains temporary.",
                  style="Panel.TLabel",wraplength=480,font=SMALL_FONT).pack(anchor="w")
        ttk.Label(body,text=f"{plan.profile.formula} · {plan.target_mass_g:.3f} g · {plan.duration_h:.2f} h\n"
                  f"Pulling {plan.profile.pulling_speed_mm_h:g} mm/h · rotation {plan.profile.rotation_rpm:g} RPM\n{scenario}",
                  style="Panel.TLabel",font=SMALL_BOLD_FONT).pack(anchor="w",pady=12)
        ttk.Label(body,text="Confirm a stable seed / melt connection. This demo freezes the selected plan and locks manual controls. "
                  "Readings continue; no controller or equipment commands will run.",style="Panel.TLabel",wraplength=480).pack(anchor="w")
        error=tk.StringVar();ttk.Label(body,textvariable=error,foreground=RED,style="Panel.TLabel",wraplength=480).pack(anchor="w",pady=6)
        def close():
            self._start_dialog=None;dialog.destroy()
        def start():
            if not self._demo_available:close();return
            try:trial=validate_trial_name(name.get())
            except ValueError as problem:error.set(str(problem));return
            if not messagebox.askyesno("Confirm demo regulation",f"Start trial ‘{trial}’ with this frozen plan?\n\n"
                "Confirm that the seed / melt connection is stable. This is a simulation only.",parent=dialog):return
            close()
            if self._on_start:self._on_start(plan,scenario,trial)
        buttons=ttk.Frame(body,style="Panel.TFrame");buttons.pack(fill="x",pady=(6,0))
        ttk.Button(buttons,text="Cancel",command=close).pack(side="right")
        ttk.Button(buttons,text="Confirm & start",style="Accent.TButton",command=start).pack(side="right",padx=8)
        dialog.protocol("WM_DELETE_WINDOW",close);dialog.bind("<Escape>",lambda _e:close())
        dialog.grab_set();entry.focus_set();entry.selection_range(0,"end")

    def _bind_plan_inputs(self):
        for key,value in self.fields.items():
            value.trace_add("write",lambda *_args,key=key:self._schedule(source=key))
        self.target_weight.trace_add("write",lambda *_args:self._schedule(source="target_weight"))

    def _schedule(self,*_args,source=None):
        if self._loading:return
        # Fill and the ruler are two ways to choose a plan. The most recent
        # edit decides which is authoritative; do not cancel a fill edit with
        # a hidden multiplier that preserves the old ruler weight.
        if source=="fill_percent":self._target_from_fill=True
        elif source=="target_weight":self._target_from_fill=False
        if self._pending is not None:self.after_cancel(self._pending)
        self._pending=self.after(40,self._update)

    def _choose_crucible(self,_event=None):
        self._select_marker(self.fields["crucible"].get())

    def _choose_recipe(self,_event=None):
        self.fields["density_g_cm3"].set(str(self._profiles[self.recipe.get()].density_g_cm3))
        self._reset_weight()

    def _reset_weight(self):
        self._select_marker(self.fields["crucible"].get())

    def _select_marker(self,crucible):
        self._apply_inputs(dict(crucible=crucible,fill_percent=default_fill_percent(crucible),mass_factor=1.))

    def _use_reference_profile(self):
        try:
            profile=self._profiles[self.recipe.get()]
            density=finite_number(self.fields["density_g_cm3"].get(),"density")
            scale=float(self.fields["crucible"].get().split()[0])/profile.reference_crucible_diameter_mm
            self.target_weight.set(profile.volume_ml*scale**3*density)
        except (ValueError,OverflowError) as error:
            self.status.set(str(error))

    def _change_yield(self):
        if self._yield_dialog is not None and self._yield_dialog.winfo_exists():
            self._yield_dialog.lift();return
        dialog=tk.Toplevel(self)
        self._yield_dialog=dialog
        dialog.title("Change charge-to-crystal yield")
        dialog.transient(self.winfo_toplevel())
        body=ttk.Frame(dialog,style="Panel.TFrame",padding=18)
        body.pack(fill="both",expand=True)
        ttk.Label(body,text="Change the planning yield",style="Panel.TLabel",font=HEADING_FONT).pack(anchor="w")
        ttk.Label(body,text="Normally keep this fixed. The target weight stays the same; the required charge changes.",
                  style="Panel.TLabel",wraplength=460).pack(anchor="w",pady=(10,12))
        candidate=tk.StringVar(value=self.fields["yield_fraction"].get())
        entry=ttk.Entry(body,textvariable=candidate,width=24)
        entry.pack(anchor="w")
        ttk.Label(body,text="Fraction in (0, 1], for example 0.55 or 55/100.",
                  style="Panel.TLabel",font=SMALL_FONT).pack(anchor="w",pady=(5,12))
        error=tk.StringVar()
        ttk.Label(body,textvariable=error,style="Panel.TLabel",foreground=RED,wraplength=460).pack(anchor="w")
        buttons=ttk.Frame(body,style="Panel.TFrame");buttons.pack(fill="x",pady=(10,0))
        def close():
            self._yield_dialog=None;dialog.destroy()
        def apply():
            try:
                if self._commit_yield(candidate.get()):close()
            except ValueError as problem:error.set(str(problem))
        ttk.Button(buttons,text="Cancel",command=close).pack(side="right")
        ttk.Button(buttons,text="Apply…",command=apply).pack(side="right",padx=8)
        dialog.protocol("WM_DELETE_WINDOW",close)
        dialog.bind("<Escape>",lambda _event:close())
        entry.focus_set()

    def _commit_yield(self,candidate):
        value=finite_number(candidate,"yield")
        if not 0<value<=1:raise ValueError("Yield must be greater than 0 and at most 1.")
        old=finite_number(self.fields["yield_fraction"].get(),"current yield")
        if not messagebox.askyesno("Confirm yield change",
            f"Change yield from {old*100:.3f}% to {value*100:.3f}%?\n\n"
            "The selected crystal weight will stay fixed. The predicted charge requirement will change.",parent=self._yield_dialog):
            return False
        self.fields["yield_fraction"].set(candidate.strip())
        return True

    def _update(self):
        self._pending=None
        try:
            values={key:variable.get() for key,variable in self.fields.items()}
            profile=self._profiles[self.recipe.get()]
            markers=default_weight_markers(profile,yield_fraction=values["yield_fraction"],density_g_cm3=values["density_g_cm3"])
            if self._target_from_fill:
                plan=build_growth_plan(profile,**values)
            else:
                # Invert the weight into the same charge-fill quantity. The
                # legacy file format can contain a base fill and multiplier;
                # normalize their product before showing or saving a GUI plan.
                selected=build_growth_plan_for_mass(profile,values["crucible"],self.target_weight.get(),
                    yield_fraction=values["yield_fraction"],density_g_cm3=values["density_g_cm3"])
                plan=build_growth_plan(profile,values["crucible"],fill_percent=min(100.,selected.effective_fill_percent),
                    yield_fraction=values["yield_fraction"],density_g_cm3=values["density_g_cm3"])
            self._loading=True
            try:
                # Keep partially typed valid fill text (e.g. '50.') intact.
                if not self._target_from_fill:self.fields["fill_percent"].set(f"{plan.fill_percent:.12g}")
                self.target_weight.set(plan.target_mass_g)
            finally:self._loading=False
            self._target_from_fill=False
            target=plan.target_mass_g
            hint="select a crucible default" if getattr(self,"compact",False) else "click a crucible icon for its default"
            self.weight_label.set(f"Target crystal weight: {target:.2f} g · {hint}")
            self.ruler.set_markers(markers,values["crucible"])
        except (ValueError,OverflowError,KeyError,tk.TclError) as error:
            self._plan=None
            self.preview.set_plan(None)
            self.charge.set("— g");self.target.set("— g");self.details.set("");self.summary.set("Invalid plan")
            self.table.delete(*self.table.get_children())
            self.status.set(str(error));self._status_label.configure(foreground=RED)
            self.save_button.state(["disabled"])
            self.start_button.set_enabled(False)
            return
        self._plan=plan
        self.charge.set(f"{plan.charge_mass_g:.3f} g")
        self.target.set(f"{plan.target_mass_g:.3f} g")
        self.details.set(f"Effective charge fill: {plan.effective_fill_percent:.2f}%\n"
                         f"Yield: {plan.yield_fraction*100:.3f}%\n"
                         f"Linear scale vs saved profile: ×{plan.linear_scale:.4f}\n"
                         f"Not incorporated (equiv.): {plan.charge_mass_g-plan.target_mass_g:.2f} g")
        self.summary.set(f"{plan.duration_h:.2f} h ({plan.duration_h/24:.2f} days) · "
                         f"{plan.profile.pulling_speed_mm_h:g} mm/h · {plan.profile.rotation_rpm:g} rpm")
        self.preview.set_plan(plan)
        self.table.delete(*self.table.get_children())
        end=0
        for stage in plan.stages:
            end+=stage.duration_h
            self.table.insert("","end",values=(stage.name,f"{stage.start_diameter_mm:.2f} → {stage.end_diameter_mm:.2f}",
                f"{stage.length_mm:.2f}",f"{stage.duration_h:.2f}",f"{end:.2f}",f"{stage.volume_ml*plan.density_g_cm3:.3f}"))
        note="35 mm default retains 50% fill; its dashed reference is 0.7× the saved 50 mm shape. " if plan.extrapolated else ""
        self.status.set(note+"Planning preview only. The weight ruler shows all three default charge/yield predictions. "
                        "Nominal timings exclude preparation, cooling and melt-level corrections.")
        self._status_label.configure(foreground=MUTED)
        self.save_button.state(["!disabled"])
        self.start_button.set_enabled(self._demo_available)

    def _apply_inputs(self,values):
        current={key:variable.get() for key,variable in self.fields.items()}
        current.update({key:str(value) for key,value in values.items() if key!="mass_factor"})
        try:
            next_plan=(build_growth_plan(self._profiles[self.recipe.get()],**current,mass_factor=values["mass_factor"])
                       if "mass_factor" in values else None)
        except (ValueError,OverflowError) as error:
            self.status.set(str(error));return
        if self._pending is not None:
            self.after_cancel(self._pending)
            self._pending=None
        self._loading=True
        try:
            for key,value in values.items():
                if key!="mass_factor":self.fields[key].set(str(value))
            if "mass_factor" in values:
                self.target_weight.set(next_plan.target_mass_g)
            self._target_from_fill=False
        finally:self._loading=False
        self._update()

    def _import_materials(self):
        try:
            values=batch_planning_inputs(self._materials_result(),self._profiles[self.recipe.get()],self.fields["crucible"].get())
        except (ValueError,KeyError,TypeError) as error:
            messagebox.showerror("Material prep batch",str(error),parent=self)
            return
        self._apply_inputs(values)

    def _save(self):
        # Flush pending input edits so an old preview cannot be saved by accident.
        if self._pending is not None:self.after_cancel(self._pending)
        self._update()
        if self._plan is None:return
        path=filedialog.asksaveasfilename(parent=self,title="Save growth plan",initialfile="cawo4-growth-plan.json",
            defaultextension=".json",filetypes=[("Growth plan","*.json")])
        if path:
            try:Path(path).write_text(json.dumps(self._plan.to_dict(),indent=2)+"\n",encoding="utf-8")
            except OSError as error:messagebox.showerror("Save growth plan",str(error),parent=self)

    def _load(self):
        path=filedialog.askopenfilename(parent=self,title="Load growth plan",filetypes=[("Growth plan","*.json")])
        if not path:return
        try:
            plan=plan_from_document(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError,ValueError,TypeError,OverflowError) as error:
            messagebox.showerror("Load growth plan",str(error),parent=self)
            return
        previous=finite_number(self.fields["yield_fraction"].get(),"current yield")
        if not math.isclose(previous,plan.yield_fraction,rel_tol=1e-12):
            if not messagebox.askyesno("Apply saved yield?",
                f"This plan changes yield from {previous*100:.3f}% to {plan.yield_fraction*100:.3f}%.\n\n"
                "Apply this yield together with the saved plan?",parent=self):
                return
        label=next((key for key,profile in self._profiles.items() if profile==plan.profile),None)
        if label is None:
            label=plan.profile.name+" · loaded plan"
            self._profiles[label]=plan.profile
            self.selector.configure(values=tuple(self._profiles))
        self.recipe.set(label)
        self._apply_inputs(dict(crucible=plan.crucible,fill_percent=plan.fill_percent,yield_fraction=plan.yield_fraction,
                               density_g_cm3=plan.density_g_cm3,mass_factor=plan.mass_factor))
