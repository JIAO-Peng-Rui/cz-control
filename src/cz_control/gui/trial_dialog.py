"""Live review with explicit manual ramps routed through existing workers."""

from dataclasses import asdict
import math
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .backend import json_value
from .theme import AMBER, BORDER, BLUE, MUTED, PANEL_2, RED, TEAL
from .trial_journal import CHARGE_BASES, fresh_snapshot, read_trial_records, recalibration_preview
from .typography import HEADING_FONT, SMALL_BOLD_FONT, SMALL_FONT
from .scrollable import ScrollablePanel
from .profile_alignment import INCIDENTS, alignment_at, reconstruct_profile, shifted_outline
from .calibration_live import anchor_for_height, live_observations, mass_marker
from .calibration_power import CalibrationPower


def profile_bounds(plan,reconstruction):
    total=sum(s.length_mm for s in plan.stages)
    if not reconstruction or not reconstruction["points"]:return 0.,total
    heights=[p["height_mm"]-reconstruction["physical_tip_mm"] for p in reconstruction["points"]]
    return min(0,min(heights)),total+max(0,max(heights))


class CalibrationProfile(tk.Canvas):
    """Recipe coordinate selector. Moving this line never moves the motor."""
    def __init__(self,parent,variable):
        super().__init__(parent,width=230,height=350,bg=PANEL_2,highlightthickness=0)
        self.variable=variable;self.plan=None;self.actual_height=None;self.reconstruction=None;self.mass_height=None
        self.bind("<Configure>",lambda _e:self.redraw())
        self.bind("<Button-1>",self._choose);self.bind("<B1-Motion>",self._choose)

    def _choose(self,event):
        if self.plan is None or not getattr(self,"enabled",True):return
        total=sum(s.length_mm for s in self.plan.stages)
        low,high=profile_bounds(self.plan,getattr(self,"reconstruction",None))
        value=max(0,min(total-0.001,low+(event.y-35)/max(1,self.winfo_height()-105)*(high-low)))
        self.variable.set(f"{value:.3f}")

    def redraw(self):
        self.delete("all")
        if self.plan is None:return
        w,h=self.winfo_width(),self.winfo_height();top=35;span=max(1,h-105)
        total=sum(s.length_mm for s in self.plan.stages);cx=w/2
        low,high=profile_bounds(self.plan,self.reconstruction)
        widths=[s.start_diameter_mm for s in self.plan.stages]
        if self.reconstruction:widths.extend(p["diameter_mm"] for p in self.reconstruction["points"])
        sx=min(max(1,w-65)/max(widths),span/(high-low))
        def y_at(z):return top+(z-low)/(high-low)*span
        outline=[]
        z=0
        for stage in self.plan.stages:
            a=stage.start_diameter_mm*sx/2;b=stage.end_diameter_mm*sx/2
            y0=y_at(z);z+=stage.length_mm;y1=y_at(z)
            self.create_polygon(cx-a,y0,cx+a,y0,cx+b,y1,cx-b,y1,fill=PANEL_2,outline="")
            if not outline:outline.append((stage.start_diameter_mm/2,0))
            outline.append((stage.end_diameter_mm/2,z))
        try:value=float(self.variable.get())
        except ValueError:return
        if not math.isfinite(value):return
        value=max(0,min(total,value));y=y_at(value)
        if self.reconstruction and self.reconstruction["points"]:
            offset=value-self.reconstruction["physical_tip_mm"]
            previous=None
            for point in shifted_outline(self.reconstruction["points"],offset):
                x=point["diameter_mm"]*sx/2;py=y_at(point["recipe_height_mm"])
                if previous is not None and previous["epoch"]==point["epoch"]:
                    for sign in (-1,1):
                        self.create_line(cx+sign*previous["diameter_mm"]*sx/2,y_at(previous["recipe_height_mm"]),
                                         cx+sign*x,py,fill=TEAL,width=3)
                for sign in (-1,1):self.create_oval(cx+sign*x-2,py-2,cx+sign*x+2,py+2,fill=TEAL,outline="")
                previous=point
        # Draw the fixed proposed outline above every estimated stroke.
        for sign in (-1,1):
            coordinates=[coordinate for r,z in outline for coordinate in (cx+sign*r*sx,y_at(z))]
            self.create_line(*coordinates,fill=MUTED,width=2,dash=(5,4))
        self.create_line(10,y,w-10,y,fill=BLUE,width=3)
        mass_height=getattr(self,"mass_height",None)
        if mass_height is not None:
            my=y_at(max(0,min(total,mass_height)))
            self.create_line(w-50,my,w-8,my,fill=AMBER,width=3,dash=(3,2))
        self.create_text(cx,15,text=f"Recipe reference: {value/total*100:.1f}%",fill=BLUE,font=SMALL_BOLD_FONT)
        self.create_text(cx,h-50,text="Dashed: fixed plan\nTeal: shifted estimate\nAmber: mass-equivalent model",fill=MUTED,font=SMALL_FONT,justify="center")
        self.create_text(cx,h-15,text="Drag blue line · no motor motion",fill=BLUE,font=SMALL_FONT)


class TrialDialog(tk.Toplevel):
    def __init__(self,parent,backend,plan,settings,*,on_power_ramp=None,on_power_hold=None,power_gate=None):
        super().__init__(parent)
        self.title("Growth trial · recording and calibration")
        self.geometry("1200x880");self.minsize(1040,740);self.transient(parent)
        self.backend=backend;self.settings=settings;self.plan=plan
        self.review=backend.trials.current;self.records=[];self._closed=False;self._busy=False
        self._results=Queue(maxsize=1);self._history=None;self._last_preview=0.
        self.reconstruction=None
        self._mass_anchor=None;self._height_update=False;self._confirming=False
        self._shape_busy=False;self._shape_results=Queue(maxsize=1);self._last_shape_refresh=0.
        body=ttk.Frame(self,style="Panel.TFrame",padding=16);body.pack(fill="both",expand=True)
        body.columnconfigure(0,weight=1);body.columnconfigure(2,weight=1);body.rowconfigure(3,weight=1)
        ttk.Label(body,text="Growth trial record",style="Panel.TLabel",font=HEADING_FONT).grid(row=0,column=0,columnspan=3,sticky="w")
        self.live_status=tk.StringVar(value="Monitoring starts with the instrument session, independently of regulation.")
        ttk.Label(body,textvariable=self.live_status,style="Panel.TLabel",foreground=TEAL,wraplength=1100).grid(
            row=1,column=0,columnspan=3,sticky="w",pady=8)
        actions=ttk.Frame(body,style="Panel.TFrame");actions.grid(row=2,column=0,columnspan=3,sticky="ew",pady=(0,10))
        self.buttons=[]
        for label,command in (("Open previous recording…",self._open),("Current trial",self._current),
                              ("Mark regulation stopped",self._stop),("End trial record",self._end),
                              ("Preview measurements…",self._show_history),("Export trial…",self._export)):
            index=len(self.buttons)
            button=ttk.Button(actions,text=label,command=command)
            button.grid(row=index//3,column=index%3,sticky="ew",padx=(0,6),pady=3);self.buttons.append(button)
        left=ScrollablePanel(body,width=290,height=490,background=PANEL_2,content_style="Card.TFrame")
        left.grid(row=3,column=0,sticky="nsew",padx=(0,10))
        new=left.content;new.configure(padding=12)
        self.power=None
        if on_power_ramp is not None and on_power_hold is not None:
            self.power=CalibrationPower(new,on_ramp=on_power_ramp,on_hold=on_power_hold,gate=power_gate,
                                        maximum=settings.maximum_power)
            self.power.pack(fill="x",pady=(0,12))
        self._new_form=ttk.Frame(new,style="Card.TFrame")
        disclosure=ttk.Button(new,text="New trial settings (slider plan)…",command=self._toggle_new_form)
        disclosure.pack(fill="x",pady=6)
        if self.review is None:self._new_form.pack(fill="x")
        new=self._new_form
        ttk.Label(new,text="New trial settings",style="Card.TLabel",font=SMALL_BOLD_FONT).pack(anchor="w")
        self.record_actual=tk.BooleanVar(value=False);self.charge_widgets={}
        ttk.Checkbutton(new,text="Also record a weighed charge",variable=self.record_actual,command=self._actual_charge).pack(anchor="w",pady=(8,0))
        self.fields={}
        for key,label,default in (("name","Trial name",""),("charge","Actual charge loaded (g)",""),
                                   ("basis","Loaded mass means",""),("operator","Operator (optional)",""),
                                   ("notes","Notes (optional)","")):
            ttk.Label(new,text=label,style="Card.TLabel",font=SMALL_FONT).pack(anchor="w",pady=(8,3))
            value=tk.StringVar(value=default);self.fields[key]=value
            widget=(ttk.Combobox(new,textvariable=value,values=CHARGE_BASES,state="readonly",style="Compact.TCombobox",width=22)
                    if key=="basis" else ttk.Entry(new,textvariable=value,style="Compact.TEntry",width=23))
            widget.pack(fill="x")
            if key in {"charge","basis"}:self.charge_widgets[key]=widget
        self._actual_charge()
        note=(f"Frozen planner: {plan.crucible} crucible\nHost-equivalent charge: {plan.charge_mass_g:.3f} g\n"
              f"Target crystal: {plan.target_mass_g:.3f} g\nYield: {100*plan.yield_fraction:.1f}%" if plan else "Select a valid growth plan first.")
        ttk.Label(new,text=note,style="Card.TLabel",wraplength=270,font=SMALL_FONT).pack(anchor="w",pady=12)
        ttk.Label(new,text="The slider supplies the plan automatically. A weighed charge is optional and does not change that plan or yield.",
                  style="Muted.TLabel",wraplength=270,font=SMALL_FONT).pack(anchor="w")
        button=ttk.Button(new,text="Confirm & record trial…",style="Accent.TButton",command=self._start)
        button.pack(fill="x",pady=12);self.buttons.append(button)

        center=ttk.Frame(body,style="Card.TFrame",padding=8);center.grid(row=3,column=1,sticky="nsew",padx=(0,10))
        self.shape_seconds=tk.StringVar(value="3600")
        ttk.Label(center,text="Shape fit period (seconds)",style="Card.TLabel",font=SMALL_FONT).pack(anchor="w")
        ttk.Entry(center,textvariable=self.shape_seconds,width=18,style="Compact.TEntry").pack(fill="x",pady=4)
        rebuild=ttk.Button(center,text="Reload estimated profile",command=self._reconstruct)
        rebuild.pack(fill="x",pady=(0,6));self.buttons.append(rebuild)
        self.height=tk.StringVar(value="0")
        self.profile=CalibrationProfile(center,self.height);self.profile.pack(fill="both",expand=True)
        ttk.Label(center,text="New recipe height (mm)",style="Card.TLabel",font=SMALL_FONT).pack(anchor="w")
        self.height_entry=ttk.Entry(center,textvariable=self.height,width=15,style="Compact.TEntry");self.height_entry.pack(fill="x",pady=4)
        self.follow_mass=tk.BooleanVar(value=False)
        ttk.Checkbutton(center,text="Follow mass model (not measured height)",variable=self.follow_mass).pack(anchor="w",pady=5)
        self.height.trace_add("write",lambda *_:self._height_changed())

        right=ScrollablePanel(body,width=320,height=490,background=PANEL_2,content_style="Card.TFrame")
        right.grid(row=3,column=2,sticky="nsew")
        review=right.content;review.configure(padding=12)
        ttk.Label(review,text="Review / recalibrate",style="Card.TLabel",font=SMALL_BOLD_FONT).pack(anchor="w")
        self.selection=tk.StringVar()
        self.selector=ttk.Combobox(review,textvariable=self.selection,state="readonly",style="Compact.TCombobox",width=27)
        self.selector.pack(fill="x",pady=8);self.selector.bind("<<ComboboxSelected>>",self._select)
        self.details=tk.StringVar(value="Start a named trial or open a previous recording.")
        ttk.Label(review,textvariable=self.details,style="Card.TLabel",wraplength=300,font=SMALL_FONT).pack(anchor="w",pady=6)
        self.preview=tk.StringVar()
        ttk.Label(review,textvariable=self.preview,style="Card.TLabel",wraplength=300,font=SMALL_FONT).pack(anchor="w",pady=8)
        self.confirmations=[]
        for text in ("Seed/melt contact is retained", "Growth regulation and translation are stopped", "Balance tare and motor zero are unchanged"):
            value=tk.BooleanVar(value=False);self.confirmations.append(value)
            ttk.Checkbutton(review,text=text,variable=value).pack(anchor="w",pady=3)
        ttk.Label(review,text="Reason category",style="Card.TLabel",font=SMALL_FONT).pack(anchor="w",pady=(8,3))
        self.incident=tk.StringVar(value=INCIDENTS[0])
        ttk.Combobox(review,textvariable=self.incident,values=INCIDENTS,state="readonly",style="Compact.TCombobox").pack(fill="x")
        ttk.Label(review,text="Reason for calibration",style="Card.TLabel",font=SMALL_FONT).pack(anchor="w",pady=(10,3))
        self.reason=tk.StringVar();ttk.Entry(review,textvariable=self.reason,style="Compact.TEntry").pack(fill="x")
        self.apply_button=ttk.Button(review,text="Save alignment · keep stopped…",style="Accent.TButton",command=self._apply)
        self.apply_button.pack(fill="x",pady=10);self.buttons.append(self.apply_button)
        ttk.Label(review,text="Lost contact, mechanical contact or uncertain power/cooling incident? Prefer a fresh attempt.\n"
                  "Resume regulation will require a separate confirmation once the controller is implemented.",
                  style="Muted.TLabel",wraplength=300,font=SMALL_FONT).pack(anchor="w")
        fresh=ttk.Button(review,text="Start fresh attempt instead…",command=self._fresh_attempt)
        fresh.pack(fill="x",pady=8);self.buttons.append(fresh)
        self.status=tk.StringVar()
        ttk.Label(body,textvariable=self.status,style="Panel.TLabel",foreground=RED,wraplength=1000,font=SMALL_FONT).grid(
            row=4,column=0,columnspan=3,sticky="w",pady=(10,0))
        self.protocol("WM_DELETE_WINDOW",self._close)
        self._timer=self.after(100,self._poll)
        if self.review:self._show_records((self.review,))

    def _limits(self):return (self.settings.minimum_position,self.settings.maximum_position)

    def _run(self,operation,success,*,message="Saved and committed. Monitoring continues. No equipment command was sent."):
        if self._busy:return
        self._success_message = message
        self._busy=True;self.status.set("Waiting for recording / validation…")
        for button in self.buttons:button.state(["disabled"])
        self.selector.configure(state="disabled")
        self.profile.enabled=False;self.height_entry.state(["disabled"])
        def work():
            try:result=(success,operation(),None)
            except Exception as error:result=(success,None,str(error))
            self._results.put_nowait(result)
        Thread(target=work,name="cz-trial-review",daemon=True).start()

    def _poll(self):
        if self._closed:return
        try:success,result,error=self._results.get_nowait()
        except Empty:pass
        else:
            self._busy=False
            for button in self.buttons:button.state(["!disabled"])
            self.selector.configure(state="readonly")
            self.profile.enabled=True;self.height_entry.state(["!disabled"])
            if error:self.status.set(error)
            else:
                self.status.set(self._success_message)
                success(result)
        if self.winfo_ismapped() and time.monotonic()-self._last_preview>=.5:
            self._last_preview=time.monotonic();self._live_tick();self._preview()
        try:
            if self._confirming or self._busy:raise Empty
            review_hash,result,error=self._shape_results.get_nowait()
        except Empty:pass
        else:
            self._shape_busy=False;self._last_shape_refresh=time.monotonic()
            if self.review is not None and self.review["hash"]==review_hash:
                if error:self.status.set(f"Profile refresh: {error}")
                else:
                    self.reconstruction=self.profile.reconstruction=result
                    self.status.set(f"Profile updated: {len(result['points'])} sections. Live monitoring continues; mass-only height is a model estimate.")
                    self._preview()
        if self.review is not None and not self._busy and not self._confirming and not self._shape_busy and time.monotonic()-self._last_shape_refresh>=30:
            live=live_observations(self.backend)
            if self.reconstruction is None or self.reconstruction["tip_position_mm"] is None or (live["position_mm"] is not None and
                    abs(live["position_mm"]-self.reconstruction["tip_position_mm"])>=.01):self._reconstruct()
        self._timer=self.after(100,self._poll)

    def _show_records(self,records):
        self.records=list(records)
        self.selector.configure(values=tuple(f"{r['state']['settings']['trial_name']} · r{r['revision']} · {r['trial_id'][:6]}" for r in records))
        self.selector.current(len(records)-1);self._select()

    def _select(self,_event=None):
        if not self.records:return
        self.review=self.records[self.selector.current()];state=self.review["state"]
        from cz_control.growth_profiles import plan_from_document
        self.profile.plan=plan_from_document(state["settings"]["plan"])
        self.profile.actual_height=None
        self.reconstruction=self.profile.reconstruction=None
        self._mass_anchor=None;self.follow_mass.set(False)
        for value in self.confirmations:value.set(False)
        self.height.set(f"{state['reference']['recipe_height_mm']:.3f}")
        settings=state["settings"]
        loaded=(f"{settings['actual_loaded_charge_g']} g ({settings['loaded_charge_basis']})"
                if settings["actual_loaded_charge_g"] is not None else "Use slider plan; no separate weighing recorded")
        self.details.set(f"{settings['trial_name']} · {state['status']}\n{settings['plan']['inputs']['crucible']} crucible\n"
                         f"Charge: {loaded}\n"
                         f"Original target: {settings['target_crystal_mass_g']:.3f} g\n"
                         f"Calibration segments: {state['calibration_count']}\nSource: {Path(self.review['path']).name}")
        if not self.review.get("clean_shutdown",False):
            self.details.set(self.details.get()+"\nSource is open / not marked cleanly closed. Review any gaps; missing samples are not reconstructed.")
        self._preview()
        self.after_idle(self._reconstruct)

    def _reconstruct(self):
        if self.review is None or self._busy or self._shape_busy or self._confirming:return
        review=self.review;seconds=self.shape_seconds.get();backend=self.backend
        self._shape_busy=True;self._last_shape_refresh=time.monotonic()
        def read():
            try:result=reconstruct_profile(review,fit_seconds=seconds,extra_path=backend.recorder.path);error=None
            except Exception as problem:result=None;error=str(problem)
            self._shape_results.put_nowait((review["hash"],result,error))
        Thread(target=read,name="cz-calibration-profile",daemon=True).start()

    def _toggle_new_form(self):
        if self._new_form.winfo_manager():self._new_form.pack_forget()
        else:self._new_form.pack(fill="x")

    def _height_changed(self):
        if self.review is not None and not self._height_update:
            try:self._mass_anchor=anchor_for_height(self.review,float(self.height.get()),live_observations(self.backend))
            except ValueError:self._mass_anchor=None
        self._preview()

    def _live_tick(self):
        live=live_observations(self.backend)
        status="ACTIVE" if live["monitoring"] else "STALE / INCOMPLETE"
        regulation="ACTIVE · manual power blocked" if live["regulation_active"] else "STOPPED / not implemented"
        mass=f"{live['mass_g']:.6f} g" if live["mass_g"] is not None else "unavailable"
        slope=f"{live['mass_slope_g_h']:+.5f} g/h" if live["mass_slope_g_h"] is not None else "collecting readings"
        self.live_status.set(f"Growth regulation: {regulation} · Monitoring: {status} · Recording: {'ACTIVE' if live['recording'] else 'FAULT / STOPPED'}\n"
            f"Live mass {mass} · slope over up to 5 min · {slope}. Monitoring continues during a pause.")
        if self.power is not None:self.power.refresh(live)
        if self.review is None:return
        if self._mass_anchor is None:
            try:self._mass_anchor=anchor_for_height(self.review,float(self.height.get()),live)
            except ValueError:return
        marker=mass_marker(self.review,self._mass_anchor,live)
        self.profile.mass_height=marker["height_mm"] if marker else None
        if marker and self.follow_mass.get() and not self._busy and not self._confirming:
            total=sum(s.length_mm for s in self.profile.plan.stages)
            self._height_update=True
            try:self.height.set(f"{min(total-.001,marker['height_mm']):.4f}")
            finally:self._height_update=False

    def _preview(self):
        if not self.review:return
        messages=[]
        live=live_observations(self.backend)
        marker=mass_marker(self.review,self._mass_anchor,live)
        if marker:
            messages.append(f"Live mass-equivalent marker: {marker['height_mm']:.3f} mm (model only)\n"
                            f"Mass drift since selection: {marker['delta_mass_g']:+.6f} g")
            if marker["clipped"]:messages.append("Mass model is outside the planned range; do not treat the endpoint as measured height.")
        if self.reconstruction is not None:
            try:
                match=alignment_at(self.profile.plan,self.reconstruction,self.height.get())
                difference=match["width_difference_mm"]
                messages.extend((f"Vertical offset: {match['offset_mm']:+.2f} mm",
                    f"Estimated equiv. width: {match['estimated_width_mm']:.2f} mm",
                    f"Width mismatch: {difference:+.2f} mm" if difference is not None else "Latest estimate is outside the planned height range"))
                if match["ambiguous_constant_width"]:messages.append("Constant width: shape alone cannot identify height.")
                messages.append("Estimated widths describe fit-window midpoints, not an exact tip.")
            except (ValueError,KeyError) as error:messages.append(str(error))
        try:
            snapshot=fresh_snapshot(self.backend)
            result=recalibration_preview(self.review["state"],self.height.get(),snapshot,self._limits())
            self.profile.actual_height=result["physical_height_mm"]
            messages.append(f"Measured progress: {result['physical_height_mm']:.2f} mm\n"
                             f"Remaining: {result['remaining_height_mm']:.2f} mm / {result['remaining_hours']:.2f} h\n"
                             f"Revised final grown mass: {result['revised_final_grown_mass_g']:.3f} g\n"
                             f"Mass change since stop/reference: {result['mass_change_since_stop_g']} g\n"
                             "Apply will read fresh measurements again.")
        except (ValueError,KeyError) as error:messages.append(f"Live validation: {error}")
        self.preview.set("\n".join(messages))
        self.profile.redraw()

    def _start(self):
        if self.plan is None:self.status.set("Select a valid growth plan first");return
        values={k:v.get() for k,v in self.fields.items()}
        measured=self.record_actual.get()
        if not messagebox.askyesno("Record named trial?","Confirm the selected slider plan and stable seed/melt contact.\n\n"
            "Start recording this named trial? No regulation or motion will start.",parent=self):return
        settings=json_value(asdict(self.settings))
        self._run(lambda:self.backend.trials.start(self.plan,name=values["name"],loaded_charge_g=values["charge"] if measured else None,
            charge_basis=values["basis"] if measured else None,operator=values["operator"],notes=values["notes"],limits=self._limits(),
            device_settings=settings,attached=True),lambda event:self._show_records((event,)))

    def _actual_charge(self):
        for key,widget in self.charge_widgets.items():
            enabled=self.record_actual.get()
            widget.configure(state=("readonly" if key=="basis" else "normal") if enabled else "disabled")

    def _current(self):
        record=self.backend.trials.current
        if record:self._show_records((record,))
        else:self.status.set("No named trial in this session")

    def _open(self):
        path=filedialog.askopenfilename(parent=self,title="Review previous trial (read-only)",
            initialdir=str(self.backend.recorder.path.parent),filetypes=[("CZ recording","*.sqlite3")])
        if path:self._run(lambda:read_trial_records(path),self._show_records,
                          message="Opened for review. The original recording is unchanged.")

    def _stop(self):
        if not messagebox.askyesno("Record stopped regulation?","Confirm regulation and translation are already stopped.\n"
            "This button only records that fact; it does not stop equipment. Recording will continue.",parent=self):return
        self._run(self.backend.trials.mark_stopped,lambda event:self._show_records((event,)))

    def _end(self):
        if not messagebox.askyesno("End named trial record?","End the named trial? Session measurement recording continues.\n"
            "This does not change equipment outputs.",parent=self):return
        self._run(self.backend.trials.end,lambda event:self._show_records((event,)))

    def _export(self):
        if self.review is None:self.status.set("Start or open a named trial first");return
        from .trial_export import export_trial
        record=self.review
        from datetime import datetime
        from .growth_demo import trial_file_stem
        state=record["state"]
        filename=trial_file_stem(state["settings"]["trial_name"],datetime.fromisoformat(state["original_baseline"]["captured_utc"]),record["trial_id"])
        path=filedialog.asksaveasfilename(parent=self,title="Export trial archive",defaultextension=".zip",
            initialfile=filename+".zip",filetypes=[("Trial archive","*.zip")])
        if not path:return
        overwrite=Path(path).exists()
        if overwrite and not messagebox.askyesno("Replace export?","Replace the existing archive? Source recordings remain unchanged.",parent=self):return
        self._run(lambda:export_trial(record,path,overwrite=overwrite),lambda result:self.status.set(f"Export saved: {result}"))

    def _show_history(self):
        if self.review is None:return
        if self._history is not None and self._history.winfo_exists():self._history._close()
        from .app import DualAxisTrendChart
        from .recording_view import RecordingHistory
        self._history=RecordingHistory(self,self.backend,DualAxisTrendChart,path=self.review["path"])

    def _apply(self):
        if self.review is None:return
        if not all(v.get() for v in self.confirmations):self.status.set("Confirm all three conditions before applying");return
        if not self.reason.get().strip():self.status.set("Enter the calibration reason");return
        if self.reconstruction is None or not self.reconstruction["points"]:
            self.status.set("Load a reliable estimated profile before aligning; otherwise use a fresh attempt.");return
        try:
            alignment_at(self.profile.plan,self.reconstruction,self.height.get())
            recalibration_preview(self.review["state"],self.height.get(),fresh_snapshot(self.backend),self._limits())
        except (ValueError,KeyError) as error:
            self.status.set(str(error));return
        self._preview()
        review=self.review;height=self.height.get();reason=self.reason.get();limits=self._limits()
        reconstruction=self.reconstruction;incident=self.incident.get()
        anchor=self._mass_anchor;follow=self.follow_mass.get()
        self._confirming=True
        try:
            confirmed=messagebox.askyesno("Save new recipe reference?",self.preview.get()+"\n\nPreserve all past measurements and save a new reference segment? "
                "The final mass may change. Regulation stays stopped. "
                +( "The followed mass model will be refreshed from the mass measured at Apply." if follow else ""),parent=self)
        finally:self._confirming=False
        if not confirmed:return
        self._run(lambda:self.backend.trials.recalibrate(review,height,limits=limits,reason=reason,
            attached=True,regulation_stopped=True,references_unchanged=True,reconstruction=reconstruction,
            incident=incident,mass_model_anchor=anchor,follow_mass_model=follow),lambda event:self._show_records((event,)))

    def _fresh_attempt(self):
        if not messagebox.askyesno("Fresh growth attempt?","End the current named trial record and return to new-trial entry?\n\n"
            "No device will move or change power. Introduce and stabilise a new seed through the normal setup procedure. "
            "Past recordings remain intact.",parent=self):return
        def ended(_result):
            self.review=None;self.records=[];self.reconstruction=self.profile.reconstruction=None
            self.details.set("Previous trial preserved. Prepare a new seed, then record a new named trial.")
            self.preview.set("");self.selection.set("");self.selector.configure(values=())
            self.profile.actual_height=None;self.profile.plan=self.plan;self.height.set("0");self.profile.redraw()
            if not self._new_form.winfo_manager():self._new_form.pack(fill="x")
        current=self.backend.trials.current
        if current and current["state"]["status"]!="ended":self._run(self.backend.trials.end,ended)
        else:ended(None)

    def _close(self):
        if self._busy:
            self.status.set("Wait for the recording operation to finish before closing this window.");return
        live=live_observations(self.backend)
        generator=live["generator"]
        if generator is not None and generator.ramp_active:
            if not messagebox.askyesno("Manual ramp still running","The generator ramp will continue in the existing worker after this window closes. "
                "Monitoring and recording also continue. Close this window?",parent=self):return
        if self._history is not None and self._history.winfo_exists():self._history._close()
        self._closed=True;self.after_cancel(self._timer);self.destroy()
