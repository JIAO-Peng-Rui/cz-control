"""Presentation-only growth playback dashboard and non-modal stage calendar."""

import calendar
from datetime import timedelta
import math
import tkinter as tk
from tkinter import ttk
from cz_control.growth_estimation import PLANNED_GROWTH_SAMPLING

from .growth_demo import fit_mass, stage_calendar
from .theme import AMBER, BLUE, BORDER, GROWTH_STAGE_COLORS, MUTED, PANEL, PANEL_2, RED, TEAL, TEXT
from .typography import BODY_FONT, ENTRY_FONT, READOUT_FONT, SECTION_FONT, SMALL_BOLD_FONT, SMALL_FONT


def planned_measurement_text():
    settings=PLANNED_GROWTH_SAMPLING
    return (f"Planned acquisition: {settings.readings_per_second:g} readings/s\n"
            f"Slope fit: last {settings.mass_rate_window_seconds:g} seconds · about "
            f"{settings.mass_rate_window_seconds/settings.sample_period_seconds:g} readings\n\n"
            "Growth feedback is not implemented. Manual UDC heating control is available in Manual setup.")


class RoundStart(tk.Canvas):
    """Keyboard-accessible circular start control, with a stable requested size."""
    def __init__(self,parent,command):
        super().__init__(parent,width=140,height=140,bg=PANEL_2,bd=0,highlightthickness=0,takefocus=True)
        self.command=command;self.enabled=True
        self.bind("<Configure>",lambda _e:self.redraw())
        self.bind("<Button-1>",lambda _e:self.invoke())
        self.bind("<Return>",lambda _e:self.invoke())
        self.bind("<space>",lambda _e:self.invoke())
        self.bind("<FocusIn>",lambda _e:self.redraw());self.bind("<FocusOut>",lambda _e:self.redraw())
        self.bind("<Enter>",lambda _e:self.configure(cursor="hand2" if self.enabled else ""))

    def set_enabled(self,enabled):self.enabled=enabled;self.redraw()

    def invoke(self):
        if self.enabled:self.command()

    def redraw(self):
        self.delete("all")
        w,h=self.winfo_width(),self.winfo_height();r=min(w,h)/2-8;cx,cy=w/2,h/2
        color=TEAL if self.enabled else MUTED
        self.create_oval(cx-r,cy-r,cx+r,cy+r,fill=color,outline=BORDER,width=3)
        if self.focus_get() is self:self.create_oval(cx-r+5,cy-r+5,cx+r-5,cy+r-5,outline=PANEL,width=2)
        self.create_text(cx,cy,text="▶\nStart\nregulation",justify="center",font=SMALL_BOLD_FONT,fill=PANEL)


def plot_points(points,maximum=1000):
    """Limit Canvas work while preserving visible extrema and endpoints."""
    if len(points)<=maximum:return points
    output=[points[0]];size=math.ceil(len(points)/max(1,(maximum-2)//2))
    for index in range(0,len(points),size):
        part=points[index:index+size]
        output.extend(sorted((min(part,key=lambda p:p[1]),max(part,key=lambda p:p[1])),key=lambda p:p[0]))
    return tuple(sorted(set(output+[points[-1]])))


def visible_mass_points(run,low,high,maximum=1000):
    """Bounded drawing samples; fit exactly these dots, never an unseen window."""
    recent=run.recent()
    first=recent[0][0] if recent else math.inf
    older=[(row[0],row[1]) for row in run.overview() if row[0]<first]
    points=tuple((t,m) for t,m in sorted(set(older+list(recent))) if low<=t<=high)
    return tuple(plot_points(points,maximum))


def calendar_start_events(rows):
    events={}
    for index,(name,start,_end) in enumerate(rows):
        local=start.astimezone()
        events.setdefault(local.date(),[]).append((index,name,local.strftime("%H:%M")))
    return events


def period_seconds(value):
    try:
        seconds=float(value)
    except (TypeError,ValueError,OverflowError) as error:
        raise ValueError("Enter a finite period of at least 1 second.") from error
    if isinstance(value,bool) or not math.isfinite(seconds) or seconds<1:
        raise ValueError("Enter a finite period of at least 1 second.")
    return seconds


class GrowthChart(tk.Canvas):
    def __init__(self,parent,*,title,mass_only=False):
        super().__init__(parent,bg=PANEL,bd=0,highlightthickness=1,highlightbackground=BORDER,height=220,width=500)
        self.title=title;self.mass_only=mass_only;self.run=None;self.window=None;self.fit_window=1.
        self.follow_h=None
        self.show_acquired=False
        self.on_view_changed=lambda _name:None
        self.last_fit=None
        self._drag=None
        self.bind("<Configure>",lambda _e:self.redraw())
        if not mass_only:
            self.bind("<MouseWheel>",self._wheel)
            self.bind("<Button-4>",lambda e:self.zoom(.8,e.x));self.bind("<Button-5>",lambda e:self.zoom(1.25,e.x))
            self.bind("<ButtonPress-1>",self._press);self.bind("<B1-Motion>",self._pan)
            self.bind("<Double-Button-1>",lambda _e:self.full())

    def full(self):
        if self.mass_only:return
        self.window=None;self.follow_h=None;self.show_acquired=self.mass_only
        self.on_view_changed("All acquired" if self.mass_only else "Full plan");self.redraw()

    def acquired(self):
        if self.mass_only:return
        self.window=None;self.follow_h=None;self.show_acquired=True
        self.on_view_changed("All acquired");self.redraw()

    def recent(self,hours=6.):
        if self.mass_only:return
        self.window=None;self.follow_h=hours;self.show_acquired=False
        self.on_view_changed("6 hours" if hours==6 else "Custom range");self.redraw()

    def bounds(self):
        if self.mass_only:
            end=self.run.elapsed_h if self.run else 0.
            return max(0,end-self.fit_window),max(end,1e-9)
        if self.window is not None:return self.window
        if getattr(self,"show_acquired",False):return 0.,max(self.run.elapsed_h if self.run else 1.,.1)
        if getattr(self,"follow_h",None) is not None:
            end=self.run.elapsed_h if self.run else 1.
            return max(0,end-self.follow_h),max(end,self.follow_h)
        return 0.,max(self.run.plan.duration_h if self.run else 1.,.01)

    def _wheel(self,event):
        if self.mass_only:return
        delta=max(-5,min(5,event.delta/120 if abs(event.delta)>=120 else event.delta))
        self.zoom(.85**delta,event.x)

    def zoom(self,factor,x=None):
        if self.mass_only or self.run is None:return
        low,high=self.bounds();ratio=.5 if x is None else max(0,min(1,(x-70)/max(1,self.winfo_width()-140)))
        span=max(.002,min(self.run.plan.duration_h,(high-low)*factor));center=low+(high-low)*ratio
        low=max(0,min(self.run.plan.duration_h-span,center-ratio*span))
        self.follow_h=None
        self.show_acquired=False;self.window=(low,low+span)
        self.on_view_changed("Custom range");self.redraw()

    def _press(self,event):
        if not self.mass_only:self._drag=(event.x,self.bounds())

    def _pan(self,event):
        if self.mass_only or self._drag is None or self.run is None:return
        x,(low,high)=self._drag;span=high-low
        shift=(x-event.x)*span/max(1,self.winfo_width()-140)
        low=max(0,min(self.run.plan.duration_h-span,low+shift))
        self.follow_h=None
        self.show_acquired=False;self.window=(low,low+span)
        self.on_view_changed("Custom range");self.redraw()

    def view_fit(self):
        if self.run is None:return (),None
        low,high=self.bounds()
        points=visible_mass_points(self.run,low,high)
        return points,fit_mass(points,max(1e-9,high-low)+1e-9,end_h=high)

    def redraw(self):
        if not self.winfo_ismapped():return
        self.delete("all");w,h=self.winfo_width(),self.winfo_height()
        if w<280 or h<140:return
        self.create_text(14,12,text=self.title,anchor="nw",width=w-28,font=SMALL_BOLD_FONT,fill=TEXT)
        if self.run is None:return
        run=self.run;low,high=self.bounds();span=max(1e-9,high-low)
        left,right,top,bottom=72,w-72,88 if self.mass_only and w>=600 else 104,h-45
        if bottom-top<30:return
        rows=run.overview() if not self.mass_only else ()
        if self.mass_only:
            mass,fit=self.view_fit()
            self.last_fit=fit
            series=[(mass,TEAL,None)]
            if fit:
                a,b=max(low,fit.first_h),min(high,fit.last_h)
                if a<b:series.append(([(a,fit.value(a)),(b,fit.value(b))],BLUE,(6,3)))
            text=(f"View fit: {fit.slope_g_h:+.4f} g/h · {fit.count} visible points · RMS {fit.rms_g:.4f} g" if fit else
                  "Fit needs 3 visible points: increase the period or reduce demo playback speed")
            self.create_text(14,35,text=text,anchor="nw",width=w-28,font=SMALL_FONT,fill=MUTED)
            values=[value for points,_color,_dash in series for _,value in points]
            power=[]
        else:
            predicted=[(low+span*i/400,run.predicted(low+span*i/400)) for i in range(401)]
            epochs=sorted({row[5] for row in rows})
            series=[(predicted,AMBER,(6,4))]+[
                ([(row[0],row[1]) for row in rows if row[5]==epoch and low<=row[0]<=high],TEAL,None) for epoch in epochs]
            values=[v for points,_,_ in series for _,v in points]
            power=[([(row[0],row[index]) for row in rows if row[5]==epoch and low<=row[0]<=high],color)
                   for index,color in ((2,BLUE),(4,RED)) for epoch in epochs]
            for x,y,label,color in ((14,34,"● Actual power",BLUE),(w/2,34,"● Target",RED),
                                    (14,54,"● Net mass",TEAL),(w/2,54,"┄ Predicted mass",AMBER)):
                self.create_text(x,y,text=label,anchor="nw",font=SMALL_FONT,fill=color)
        def limits(values,minimum=.02):
            if not values:return 0.,1.
            a,b=min(values),max(values);pad=max((b-a)*.1,minimum)
            return a-pad,b+pad
        ymin,ymax=limits(values,.001 if self.mass_only else .02)
        pmin,pmax=limits([v for points,_ in power for _,v in points])
        X=lambda t:left+(t-low)/span*(right-left)
        Y=lambda v:bottom-(v-ymin)/(ymax-ymin)*(bottom-top)
        P=lambda v:bottom-(v-pmin)/(pmax-pmin)*(bottom-top)
        ticks=3 if bottom-top<100 or right-left<400 else 5
        mass_decimals=max(0,min(8,math.ceil(-math.log10((ymax-ymin)/(ticks-1)))))
        power_decimals=max(0,min(8,math.ceil(-math.log10((pmax-pmin)/(ticks-1)))))
        for i in range(ticks):
            fraction=i/(ticks-1)
            y=top+(bottom-top)*fraction
            self.create_line(left,y,right,y,fill=BORDER)
            self.create_text(right+6,y,text=f"{ymax-(ymax-ymin)*fraction:.{mass_decimals}f}",anchor="w",font=SMALL_FONT,fill=AMBER)
            if power:self.create_text(left-6,y,text=f"{pmax-(pmax-pmin)*fraction:.{power_decimals}f}",anchor="e",font=SMALL_FONT,fill=BLUE)
            moment=run.started_utc+timedelta(hours=low+span*fraction)
            date_format="%d %b\n%H:%M:%S" if span<=1 else "%d %b\n%H:%M"
            self.create_text(X(low+span*fraction),bottom+8,text=moment.astimezone().strftime(date_format),
                             anchor="n",font=SMALL_FONT,fill=MUTED)
        self.create_text(right,top-10,text="Net mass (g)",anchor="se",font=SMALL_FONT,fill=AMBER)
        if power:self.create_text(left,top-10,text="Power (%)",anchor="sw",font=SMALL_FONT,fill=BLUE)
        if not self.mass_only:
            start=0.
            for index,stage in enumerate(run.plan.stages):
                if low<=start<=high:
                    x=X(start);color=GROWTH_STAGE_COLORS[index]
                    self.create_line(x,top,x,bottom,fill=color,dash=(3,5))
                    self.create_text(x+4,top+4,text=str(index+1),anchor="nw",font=SMALL_BOLD_FONT,fill=color)
                start+=stage.duration_h
        for index,(points,color,dash) in enumerate(series):
            if self.mass_only and index==0:
                for t,value in points:
                    x,y=X(t),Y(value)
                    self.create_oval(x-2.8,y-2.8,x+2.8,y+2.8,fill=color,outline="")
                continue
            pairs=plot_points(points)
            if len(pairs)>1:self.create_line(*[n for t,v in pairs for n in (X(t),Y(v))],fill=color,width=2,**({"dash":dash} if dash else {}))
            elif pairs:
                x,y=X(pairs[0][0]),Y(pairs[0][1]);self.create_oval(x-2,y-2,x+2,y+2,fill=color,outline="")
        for points,color in power:
            pairs=plot_points(points)
            if len(pairs)>1:self.create_line(*[n for t,v in pairs for n in (X(t),P(v))],fill=color,width=1.5)
        if low<=run.elapsed_h<=high:
            x=X(run.elapsed_h);self.create_line(x,top,x,bottom,fill=MUTED,dash=(2,3))


class GrowingProfile(tk.Canvas):
    def __init__(self,parent):
        super().__init__(parent,width=220,height=400,bg=PANEL_2,bd=0,highlightthickness=0)
        self.run=None;self.bind("<Configure>",lambda _e:self.redraw())

    def redraw(self):
        if not self.winfo_ismapped() or self.run is None:return
        self.delete("all");run=self.run;w,h=self.winfo_width(),self.winfo_height()
        plan=run.plan;length=sum(s.length_mm for s in plan.stages)
        scale=min(max(1,h-130)/length,max(1,w-80)/max(s.start_diameter_mm for s in plan.stages))
        cx,top=w/2,64
        self.create_text(cx,14,text="Crystal profile",font=SMALL_BOLD_FONT,fill=TEXT)
        percent=max(0,min(100,100*run.elapsed_h/plan.duration_h))
        self.create_text(cx,37,text=f"{percent:.1f}% of planned height",font=SMALL_BOLD_FONT,fill=BLUE)
        z=0.;right=[]
        for stage in plan.stages:
            if not right:right.append((stage.start_diameter_mm/2,z))
            z+=stage.length_mm;right.append((stage.end_diameter_mm/2,z))
        outline=[(cx-r*scale,top+z*scale) for r,z in right]+[(cx+r*scale,top+z*scale) for r,z in reversed(right)]
        samples=run.outline()
        for epoch in sorted({sample[2] for sample in samples}):
            segment=[sample for sample in samples if sample[2]==epoch]
            for sign in (-1,1):
                if len(segment)>1:self.create_line(*[v for z,d,_epoch in segment for v in (cx+sign*d/2*scale,top+z*scale)],fill=TEAL,width=3)
        self.create_polygon(*[p for pair in outline for p in pair],fill="",outline=MUTED,dash=(5,4),width=2)
        grown=run.elapsed_h*plan.profile.pulling_speed_mm_h
        y=top+grown*scale
        self.create_line(12,y,w-12,y,fill=BLUE,width=2)
        self.create_text(12,y-4,text=f"{run.elapsed_h:.1f} h",anchor="sw",fill=BLUE,font=SMALL_FONT)
        self.create_text(cx,h-42,text="Dashed: planned\nSolid: mass-derived estimate",justify="center",fill=MUTED,font=SMALL_FONT)


class StageCalendar(tk.Toplevel):
    def __init__(self,parent,run):
        super().__init__(parent);self.title("Growth stage calendar · demo time");self.transient(parent.winfo_toplevel())
        self.run=run;self.month=run.started_utc.astimezone().replace(day=1)
        self.rows=stage_calendar(run.plan,run.started_utc)
        body=ttk.Frame(self,style="Panel.TFrame",padding=16);body.pack(fill="both",expand=True)
        ttk.Label(body,text="Predicted stage schedule · local time",style="Panel.TLabel",font=SECTION_FONT).pack(anchor="w")
        bar=ttk.Frame(body,style="Panel.TFrame");bar.pack(fill="x",pady=10)
        ttk.Button(bar,text="‹",width=3,command=lambda:self.shift(-1)).pack(side="left")
        self.month_label=tk.StringVar();ttk.Label(bar,textvariable=self.month_label,style="Panel.TLabel").pack(side="left",expand=True)
        ttk.Button(bar,text="›",width=3,command=lambda:self.shift(1)).pack(side="right")
        self.grid_frame=ttk.Frame(body,style="Panel.TFrame");self.grid_frame.pack(fill="x")
        legend=ttk.Frame(body,style="Panel.TFrame");legend.pack(fill="x",pady=(8,0))
        for index,label in enumerate(("Neck","Shoulder","Body","Tail")):
            tk.Label(legend,text=f"{index+1} · {label}",bg=GROWTH_STAGE_COLORS[index],fg=PANEL,
                     font=SMALL_BOLD_FONT,padx=7,pady=4).pack(side="left",padx=(0,5))
        table=ttk.Treeview(body,columns=("phase","start","finish"),show="headings",height=4)
        for key,title,width in (("phase","Stage",160),("start","Starts",175),("finish","Finishes",175)):
            table.heading(key,text=title);table.column(key,width=width)
        for index,(name,start,end) in enumerate(self.rows):
            tag=f"stage-{index}";table.tag_configure(tag,foreground=GROWTH_STAGE_COLORS[index])
            table.insert("","end",tags=(tag,),values=(f"{index+1} · {name}",start.astimezone().strftime("%d %b %Y %H:%M"),end.astimezone().strftime("%d %b %Y %H:%M")))
        table.pack(fill="both",expand=True,pady=12)
        ttk.Label(body,text="Numbered colours mark each stage start; grey marks completion. Demo dates are accelerated.\n"
                  "This window only displays the frozen plan and does not control the session.",style="Panel.TLabel",font=SMALL_FONT).pack(anchor="w")
        ttk.Button(body,text="Close",command=self.destroy).pack(anchor="e",pady=(10,0))
        self.bind("<Escape>",lambda _e:self.destroy());self.draw()

    def shift(self,delta):
        month=self.month.year*12+self.month.month-1+delta
        self.month=self.month.replace(year=month//12,month=month%12+1);self.draw()

    def draw(self):
        for widget in self.grid_frame.winfo_children():widget.destroy()
        self.month_label.set(self.month.strftime("%B %Y"))
        events=calendar_start_events(self.rows)
        finish=self.rows[-1][2].astimezone()
        for col,name in enumerate(calendar.day_abbr):
            self.grid_frame.columnconfigure(col,weight=1)
            tk.Label(self.grid_frame,text=name,bg=PANEL,fg=MUTED,font=SMALL_BOLD_FONT).grid(row=0,column=col,sticky="ew")
        for row,week in enumerate(calendar.Calendar().monthdatescalendar(self.month.year,self.month.month),1):
            for col,date in enumerate(week):
                cell=tk.Frame(self.grid_frame,bg=PANEL_2)
                cell.grid(row=row,column=col,sticky="nsew",padx=1,pady=1)
                tk.Label(cell,text=str(date.day),bg=PANEL_2,fg=TEXT if date.month==self.month.month else MUTED,
                         font=BODY_FONT,pady=5).pack(fill="x")
                for index,_name,when in events.get(date,()):
                    tk.Label(cell,text=f"{index+1} · {when}",bg=GROWTH_STAGE_COLORS[index],fg=PANEL,
                             font=SMALL_FONT,padx=3,pady=2).pack(fill="x",padx=2,pady=(0,2))
                if date==finish.date():
                    tk.Label(cell,text=f"✓ {finish:%H:%M}",bg=MUTED,fg=PANEL,font=SMALL_FONT,pady=2).pack(fill="x",padx=2,pady=(0,2))


class GrowthDashboard(ttk.Frame):
    def __init__(self,parent,*,on_stop,on_plan,simulation=True,on_trial=None):
        super().__init__(parent,style="Panel.TFrame",padding=12)
        self.run=None;self._calendar=None;self.simulation=simulation
        for col,weight in ((0,6),(1,2),(2,2)):self.columnconfigure(col,weight=weight)
        self.rowconfigure(2,weight=1);self.rowconfigure(4,weight=1)
        self.banner=tk.StringVar(value="DEMO · no controller or equipment commands")
        banner=ttk.Label(self,textvariable=self.banner,style="Panel.TLabel",font=SECTION_FONT,foreground=TEAL,width=1,wraplength=1100)
        banner.grid(row=0,column=0,columnspan=3,sticky="ew",pady=(0,6))
        self.bind("<Configure>",lambda event:banner.configure(wraplength=max(300,event.width-24)))
        tools=ttk.Frame(self,style="Panel.TFrame");tools.grid(row=1,column=0,sticky="ew",pady=(0,6))
        self.chart=GrowthChart(self,title="Growth trend · power and mass")
        self.chart.grid(row=2,column=0,sticky="nsew",padx=(0,10))
        self.recent_hours=6
        self.recent_label=tk.StringVar(value="Last 6 h")
        for col,(label,command) in enumerate((("Full plan",self.chart.full),("Since start",self.chart.acquired),
                (None,self._follow_recent),("＋",lambda:self._change_recent_hours(1)),("−",lambda:self._change_recent_hours(-1)))):
            options={"textvariable":self.recent_label} if label is None else {"text":label}
            ttk.Button(tools,command=command,**options,**({"width":3} if col>=3 else {})).grid(row=0,column=col,padx=(0,5))
        ttk.Label(tools,text="Wheel: zoom · drag: pan",style="Panel.TLabel",foreground=MUTED,font=SMALL_FONT).grid(row=1,column=0,columnspan=5,sticky="w",pady=(3,0))
        fit_tools=ttk.Frame(self,style="Panel.TFrame");fit_tools.grid(row=3,column=0,sticky="ew",pady=6)
        fit_tools.columnconfigure(2,weight=1)
        ttk.Label(fit_tools,text="Lookback (seconds)",style="Panel.TLabel").grid(row=0,column=0,padx=(0,8))
        self.period_seconds=tk.StringVar(value="21600")
        self.period_entry=ttk.Entry(fit_tools,textvariable=self.period_seconds,style="Compact.TEntry",width=12)
        self.period_entry.grid(row=0,column=1,padx=(0,8))
        self.period_entry.bind("<Return>",self._apply_period)
        ttk.Button(fit_tools,text="Apply",command=self._apply_period).grid(row=0,column=2,sticky="w")
        self.period_status=tk.StringVar(value="Last 21600 s → now · Demo uses accelerated growth time")
        self.period_feedback=ttk.Label(fit_tools,textvariable=self.period_status,style="Panel.TLabel",font=SMALL_FONT,
                                       foreground=MUTED,wraplength=480)
        self.period_feedback.grid(row=1,column=0,columnspan=3,sticky="w",pady=(3,0))
        self.mass_chart=GrowthChart(self,title="Net mass · linear regression",mass_only=True)
        self.mass_chart.fit_window=6.;self.mass_chart.grid(row=4,column=0,sticky="nsew",padx=(0,10))
        metrics=ttk.Frame(self,style="Card.TFrame",padding=12);metrics.grid(row=1,column=1,rowspan=4,sticky="nsew",padx=(0,10))
        metrics.columnconfigure(0,weight=1)
        metrics.rowconfigure(0,weight=1,uniform="parameter-halves");metrics.rowconfigure(1,weight=1,uniform="parameter-halves")
        readouts=ttk.Frame(metrics,style="Card.TFrame");readouts.grid(row=0,column=0,sticky="nsew")
        readouts.columnconfigure(1,weight=1,minsize=110);self.values={}
        ttk.Label(readouts,text="Live parameters",style="Card.TLabel",font=SMALL_BOLD_FONT).grid(row=0,column=0,columnspan=2,sticky="w",pady=(0,6))
        labels=(("Working power","Working power"),("Actual power","Actual power"),("Target","Target"),
            ("Rotation","Rotation"),("Pulling speed","Pulling"),("Visible mass slope","Mass slope (view)"),
            ("Target crystal","Target mass"),("Stage","Stage"),("Height grown","Height"),("Time remaining","Remaining"))
        for row,(title,label) in enumerate(labels,1):
            ttk.Label(readouts,text=label,style="Card.TLabel",font=SMALL_FONT).grid(row=row,column=0,sticky="w",padx=(0,8),pady=1)
            variable=tk.StringVar(value="—");self.values[title]=variable
            ttk.Label(readouts,textvariable=variable,style="Card.TLabel",font=READOUT_FONT if row<=3 else SMALL_BOLD_FONT,
                      width=1,anchor="e",foreground=(TEXT, TEAL, BLUE)[row-1] if row<=3 else TEXT).grid(row=row,column=1,sticky="ew",pady=1)
        ttk.Button(readouts,text="Stage calendar…",command=self._calendar_open).grid(row=11,column=0,columnspan=2,sticky="ew",pady=(6,0))
        reserved=ttk.Frame(metrics,style="Card.TFrame",padding=(0,10,0,0));reserved.grid(row=1,column=0,sticky="nsew")
        reserved.columnconfigure(0,weight=1)
        ttk.Separator(reserved,orient="horizontal").grid(row=0,column=0,sticky="ew",pady=(0,10))
        ttk.Label(reserved,text="Controller settings",style="Card.TLabel",font=SMALL_BOLD_FONT).grid(row=1,column=0,sticky="w")
        ttk.Label(reserved,text=planned_measurement_text(),style="Muted.TLabel",
                  font=SMALL_FONT,wraplength=220,width=1).grid(row=2,column=0,sticky="ew",pady=(6,0))
        self.profile=GrowingProfile(self);self.profile.grid(row=1,column=2,rowspan=4,sticky="nsew")
        footer=ttk.Frame(self,style="Panel.TFrame");footer.grid(row=5,column=0,columnspan=3,sticky="ew",pady=(10,0))
        self.pause_button=ttk.Button(footer,text="Pause demo",command=self._pause);self.pause_button.pack(side="left")
        self.next_button=ttk.Button(footer,text="Next stage ▷",command=self._next);self.next_button.pack(side="left",padx=6)
        ttk.Button(footer,text="End demo",command=on_stop,style="Danger.TButton").pack(side="left")
        if on_trial:ttk.Button(footer,text="Trial record / Calibrate…",command=on_trial).pack(side="left",padx=6)
        self.plan_button=ttk.Button(footer,text="Back to plan",command=on_plan);self.plan_button.pack(side="right")
        self.set_simulation(simulation)
        self.speed=tk.StringVar(value="3600×")
        combo=ttk.Combobox(footer,textvariable=self.speed,values=("60×","600×","3600×","14400×"),font=ENTRY_FONT,
                           style="Compact.TCombobox",width=9,state="readonly")
        combo.pack(side="right",padx=10);combo.bind("<<ComboboxSelected>>",lambda _e:self.run.set_speed(float(self.speed.get()[:-1])) if self.run else None)
        ttk.Label(footer,text="Playback speed",style="Panel.TLabel").pack(side="right")
        ttk.Label(self,text="Approximation: circular section, constant pulling speed and density; no buoyancy, meniscus or melt-level correction.\n"
                  "The fitted outline cannot detect asymmetry. The predicted curve is net grown mass, excluding seed/tare.",
                  style="Panel.TLabel",foreground=MUTED,font=SMALL_FONT,wraplength=1100).grid(row=6,column=0,columnspan=3,sticky="w",pady=(6,0))

    def set_run(self,run):
        if self._calendar is not None and self._calendar.winfo_exists():self._calendar.destroy()
        self._calendar=None
        self.run=run;self.chart.run=run;self.mass_chart.run=run;self.profile.run=run
        self.chart.window=self.mass_chart.window=None;self.chart.follow_h=getattr(self,"recent_hours",6)
        self.chart.show_acquired=self.mass_chart.show_acquired=False
        seconds=self.mass_chart.fit_window*3600
        self.period_seconds.set(f"{seconds:g}")
        self.period_status.set(f"Last {seconds:g} s → now · Demo uses accelerated growth time")
        self.period_feedback.configure(foreground=MUTED)
        self.speed.set(f"{run.speed:g}×");self.refresh()

    def _follow_recent(self):
        self.chart.recent(self.recent_hours)

    def _change_recent_hours(self,delta):
        self.recent_hours=max(1,self.recent_hours+int(delta))
        self.recent_label.set(f"Last {self.recent_hours} h")
        self._follow_recent()

    def set_simulation(self,simulation):
        self.simulation=bool(simulation)
        if self.simulation:self.plan_button.pack(side="right")
        else:self.plan_button.pack_forget()

    def clear_run(self):
        if self._calendar is not None and self._calendar.winfo_exists():self._calendar.destroy()
        self._calendar=None;self.run=None
        self.chart.run=self.mass_chart.run=self.profile.run=None
        self.chart.delete("all");self.mass_chart.delete("all");self.profile.delete("all")

    def _apply_period(self,_event=None):
        try:seconds=period_seconds(self.period_seconds.get())
        except ValueError as error:
            self.period_status.set(str(error));self.period_feedback.configure(foreground=RED)
            return False
        self.mass_chart.fit_window=seconds/3600
        self.period_status.set(f"Last {seconds:g} s → now · Demo uses accelerated growth time")
        self.period_feedback.configure(foreground=MUTED)
        self.refresh()
        return True

    def _pause(self):
        if self.run and self.run.active:self.run.pause();self.refresh()

    def _next(self):
        if self.run and self.run.active:self.run.next_stage();self.refresh()

    def _calendar_open(self):
        if self.run is None:return
        if self._calendar is not None and self._calendar.winfo_exists():self._calendar.lift();return
        self._calendar=StageCalendar(self,self.run)

    def refresh(self):
        if self.run is None or not self.winfo_ismapped():return
        run=self.run;h=run.elapsed_h;plan=run.plan
        actual,working,target=run.powers(h)
        self.chart.redraw();self.mass_chart.redraw();self.profile.redraw()
        fit=self.mass_chart.last_fit
        stage="Finished";end=0.
        for section in plan.stages:
            end+=section.duration_h
            if h<end:stage=section.name.split(" / ")[-1].capitalize();break
        values={"Working power":f"{working:.3f}%","Actual power":f"{actual:.3f}%","Target":f"{target:.3f}%",
                "Rotation":f"{plan.profile.rotation_rpm:g} RPM","Pulling speed":f"{plan.profile.pulling_speed_mm_h:g} mm/h",
                "Visible mass slope":f"{fit.slope_g_h:+.4f} g/h" if fit else "Collecting…","Target crystal":f"{plan.target_mass_g:.3f} g","Stage":stage,
                "Height grown":f"{h*plan.profile.pulling_speed_mm_h:.2f} mm",
                "Time remaining":f"{max(0,plan.duration_h-h):.2f} h"}
        for key,value in values.items():self.values[key].set(value)
        self.banner.set(f"DEMO · {run.trial_name} · {run.state} · {run.scenario} · no controller / no equipment commands")
        self.pause_button.configure(text="Resume demo" if run.state=="Paused" else "Pause demo")
        self.pause_button.state(["!disabled"] if run.active else ["disabled"])
        self.next_button.state(["!disabled"] if run.active else ["disabled"])
        self.plan_button.state(["disabled"] if run.active else ["!disabled"])
