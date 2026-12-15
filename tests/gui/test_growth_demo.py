"""Playback is view-independent, bounded, and cannot command a physical device."""

from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import math
from pathlib import Path
import plistlib
from queue import Empty
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from cz_control.growth_profiles import build_growth_plan, load_growth_profiles
from cz_control.gui import app as app_module
from cz_control.gui.theme import BLUE, TEAL
from cz_control.gui.app import ControlDashboard
from cz_control.gui.backend import SessionBackend
from cz_control.gui.growth_demo import DemoGrowthRun, diameter_from_mass_rate, fit_mass, mass_at, stage_calendar, validate_trial_name
from cz_control.gui.growth_display import GrowthChart, GrowthDashboard, GrowingProfile, RoundStart, calendar_start_events, period_seconds, plot_points, visible_mass_points
from cz_control.gui.theme import GROWTH_STAGE_COLORS
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent


class Clock:
    now=0.
    def __call__(self):return self.now


@pytest.fixture
def plan():return build_growth_plan(load_growth_profiles()[0])


def test_mass_integral_matches_each_stage_and_final_plan(plan):
    elapsed=mass=0.
    assert mass_at(plan,0)==0
    for stage in plan.stages:
        elapsed+=stage.duration_h;mass+=stage.volume_ml*plan.density_g_cm3
        assert mass_at(plan,elapsed)==pytest.approx(mass)
    assert mass_at(plan,plan.duration_h+100)==pytest.approx(plan.target_mass_g)
    assert mass_at(plan,-1)==0


def test_neck_and_body_rate_invert_to_the_planned_diameter(plan):
    for index in (0,2):
        start=sum(stage.duration_h for stage in plan.stages[:index])
        rate=(mass_at(plan,start+1)-mass_at(plan,start))
        assert diameter_from_mass_rate(rate,plan.density_g_cm3,plan.profile.pulling_speed_mm_h)==pytest.approx(plan.stages[index].start_diameter_mm)
    assert diameter_from_mass_rate(-.1,6.,.7) is None


def test_fit_is_centred_handles_large_times_and_rejects_insufficient_or_flat_time():
    points=[(1e8+i,4+2*i) for i in range(10)]
    fit=fit_mass(points,4)
    assert fit.count==5 and fit.slope_g_h==pytest.approx(2)
    assert fit.value(1e8+9)==pytest.approx(22)
    assert fit.rms_g==pytest.approx(0)
    assert fit_mass(points[:2],4) is None
    assert fit_mass([(0,1),(0,2),(0,3)],1) is None
    with pytest.raises(ValueError):fit_mass(points,0)


def test_elapsed_time_and_pause_do_not_depend_on_a_view_or_timer(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock,speed=3600)
    clock.now=10
    assert run.elapsed_h==10
    run.set_speed(600);clock.now+=6
    assert run.elapsed_h==11
    run.pause();clock.now+=100
    assert run.elapsed_h==11 and run.state=="Paused" and run.active
    run.pause();clock.now+=6
    assert run.elapsed_h==12
    run.stop();clock.now+=100
    assert run.elapsed_h==12 and not run.active and run.state=="Stopped"


def test_full_cycle_is_bounded_and_stage_jump_resets_local_fit(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock,speed=3600)
    reading=BalanceSnapshot(Decimal(245),"g",True)
    for index in range(12000):
        clock.now=plan.duration_h*index/11999
        run.project(reading)
    assert len(run.recent())<=4096
    assert len(run.overview())<=4100
    assert len(run.outline())<=1024
    assert run.state=="Completed" and not run.active
    assert run.overview()[-1][1]==pytest.approx(round(plan.target_mass_g,3),abs=.001)
    clock.now=0;other=DemoGrowthRun(plan,clock=clock)
    other.project(reading);other.next_stage()
    assert other.elapsed_h==plan.stages[0].duration_h
    assert other.recent()==()
    other.project(reading)
    assert other.overview()[-1][-1]==1 # discontinuities are tagged, never treated as measured intervals


@pytest.mark.parametrize("scenario",DemoGrowthRun.SCENARIOS)
def test_scenarios_are_synthetic_and_inputs_are_immutable(plan,scenario):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock,scenario=scenario,baseline_g=245)
    clock.now=50
    original=BalanceSnapshot(Decimal(245),"g",True)
    projected=run.project(original)
    assert original.value==245
    assert projected.unit=="g" and projected.value.as_tuple().exponent>=-3
    if scenario=="Flat mass":assert projected.value==245


def test_calendar_has_exact_contiguous_aware_start_and_finish_dates(plan):
    start=datetime(2026,11,6,12,tzinfo=timezone.utc)
    rows=stage_calendar(plan,start)
    assert rows[0][1]==start
    assert all(rows[i][2]==rows[i+1][1] for i in range(3))
    assert (rows[-1][2]-start).total_seconds()/3600==pytest.approx(plan.duration_h)


def test_new_run_discards_calendar_for_previous_frozen_plan(plan):
    destroyed=[]
    calendar_window=SimpleNamespace(winfo_exists=lambda:True,destroy=lambda:destroyed.append(True))
    chart=SimpleNamespace(window=(1,2));mass_chart=SimpleNamespace(window=(1,2),fit_window=6.)
    panel=SimpleNamespace(_calendar=calendar_window,chart=chart,mass_chart=mass_chart,profile=SimpleNamespace(),
        speed=SimpleNamespace(set=lambda value:None),period_seconds=SimpleNamespace(set=lambda value:None),
        period_status=SimpleNamespace(set=lambda value:None),period_feedback=SimpleNamespace(configure=lambda **kwargs:None),refresh=lambda:None)
    run=DemoGrowthRun(plan)
    GrowthDashboard.set_run(panel,run)
    assert destroyed==[True] and panel._calendar is None
    assert panel.chart.run is panel.mass_chart.run is panel.profile.run is run
    assert panel.chart.window is panel.mass_chart.window is None
    assert panel.chart.follow_h==6


def test_completed_demo_remains_completed_after_releasing_manual_lock(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock)
    clock.now=plan.duration_h+1
    run.stop()
    assert run.state=="Completed" and not run.active


def test_demo_uses_shared_acquisition_once_and_is_deleted_after_session(tmp_path,plan):
    backend=SessionBackend(tmp_path,temporary=True);backend.start();path=backend.recorder.path
    clock=Clock();run=backend.start_growth_demo(plan,clock=clock,baseline_g=245)
    clock.now=10
    backend.put(DeviceEvent.now("balance","reading",BalanceSnapshot(Decimal(1),"g",True)))
    assert backend.latest("balance").payload.value==Decimal(str(round(245+mass_at(plan,10),3)))
    assert len(backend.history("weight_g"))==len(run.recent())==1
    assert path.exists() and not list(tmp_path.iterdir())
    backend.end_growth_demo()
    backend.put(DeviceEvent.now("balance","reading",BalanceSnapshot(Decimal(2),"g",True)))
    assert backend.latest("balance").payload.value==2
    assert backend.close() and not path.parent.exists()


def test_physical_backend_refuses_demo_and_retains_recording(tmp_path,plan):
    backend=SessionBackend(tmp_path,simulation=False,temporary=True);backend.start()
    with pytest.raises(ValueError,match="only in Demo"):
        backend.start_growth_demo(plan)
    assert backend.growth_demo is None and not backend.temporary
    path=backend.recorder.path;backend.close()
    assert path.exists()


@pytest.mark.parametrize("device,label",[("generator","start ramp"),("generator","hold ramp"),
    ("translation","stop"),("rotation","safe stop")])
def test_manual_command_lock_is_enforced_before_worker_submission(device,label):
    calls=[]
    app=SimpleNamespace(_growth_locked=True,workers={device:SimpleNamespace(submit=lambda *a,**k:calls.append(a))},
                        _log=lambda *a,**k:None)
    app._end_growth_demo=lambda **kwargs:pytest.fail("a manual button must not end growth")
    assert ControlDashboard._submit(app,device,label,lambda device:pytest.fail("must not run")) is False
    assert calls==[]


def test_declining_window_close_preserves_session_and_every_runtime(monkeypatch):
    monkeypatch.setattr(app_module.messagebox,"askyesno",lambda *a,**k:False)
    app=SimpleNamespace(_closing=False,_growth_locked=True)
    ControlDashboard._on_close(app)
    assert app._closing is False


def test_confirming_exit_waits_for_final_worker_event_before_closing_recording(monkeypatch,tmp_path):
    backend=SessionBackend(tmp_path,simulation=False);backend.start()
    actions=[]
    worker=SimpleNamespace(running=True)
    def stop(**kwargs):
        backend.put(DeviceEvent.now("balance","reading",BalanceSnapshot(Decimal(42),"g",True)))
        worker.running=False;actions.append("worker stopped")
    worker.stop=stop
    class Immediate:
        def __init__(self,*,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(app_module,"Thread",Immediate)
    monkeypatch.setattr(app_module.messagebox,"askyesno",lambda *a,**k:True)
    app=SimpleNamespace(_closing=False,_growth_locked=False,_limit_cancel=Event(),_step_permit=None,
        _discovery_cancel=Event(),_session_connect_cancel=Event(),_end_translation_jog=lambda:None,
        _stop_calibration_jog=lambda:None,workers={"balance":worker},events=backend,
        destroy=lambda:actions.append("window destroyed"))
    app._await_shutdown=lambda:ControlDashboard._await_shutdown(app)
    ControlDashboard._on_close(app)
    assert actions==["worker stopped","window destroyed"]
    with sqlite3.connect(backend.recorder.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]==1
        assert connection.execute("SELECT value FROM metadata WHERE key='clean_shutdown'").fetchone()[0]=="true"


def test_growth_projection_keeps_sampling_across_all_workspaces(tmp_path,plan):
    from cz_control.gui.runtime import DeviceWorker
    clock=Clock();backend=SessionBackend(tmp_path);backend.start()
    run=backend.start_growth_demo(plan,clock=clock)
    sampled=Event();count=[]
    def poll(_device):
        count.append(1);sampled.set()
        return BalanceSnapshot(Decimal(0),"g",True)
    worker=DeviceWorker("balance",object(),poll,backend,interval_seconds=.005)
    class View:
        def grid(self):pass
        def grid_remove(self):pass
        def configure(self,**kwargs):pass
        def refresh(self):pass
    app=SimpleNamespace(events=backend,_setup_workspace_widgets=[View()],growth_workspace=View(),growth_dashboard=View(),
        materials_workspace=View(),setup_workspace_button=View(),growth_workspace_button=View(),materials_workspace_button=View(),
        _growth_view_live=True,_redraw_process_chart=lambda:None,_display_reading=lambda *_args:None)
    worker.start()
    try:
        for index,mode in enumerate(("setup","materials","growth","setup","materials","growth"),1):
            sampled.clear();clock.now=index
            ControlDashboard._switch_workspace(app,mode)
            assert sampled.wait(1)
        assert run.elapsed_h==6 and app.events is backend and worker.running
    finally:worker.stop();backend.close()
    with sqlite3.connect(backend.recorder.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events WHERE kind='reading'").fetchone()[0]==len(count)
    assert len(run.recent())>=3


def test_round_start_cannot_invoke_when_disabled():
    calls=[]
    button=SimpleNamespace(enabled=False,command=lambda:calls.append(1))
    RoundStart.invoke(button);assert not calls
    button.enabled=True;RoundStart.invoke(button);assert calls==[1]


def test_plot_reduction_keeps_extrema_and_whole_run_endpoints():
    points=[(i,100 if i==3210 else -100 if i==6543 else 0) for i in range(10000)]
    reduced=plot_points(points,1000)
    assert len(reduced)<=1000
    assert reduced[0]==points[0] and reduced[-1]==points[-1]
    assert (3210,100) in reduced and (6543,-100) in reduced


class Canvas:
    def __init__(self,run,width=750,height=350):
        self.run=run;self.width=width;self.height=height;self.items=[]
        self.title="Growth";self.mass_only=False;self.window=None;self.fit_window=6.
    def winfo_ismapped(self):return True
    def winfo_width(self):return self.width
    def winfo_height(self):return self.height
    def delete(self,*args):self.items.clear()
    def create_text(self,*args,**kw):self.items.append(("text",args,kw))
    def create_line(self,*args,**kw):
        assert all(math.isfinite(v) for v in args)
        self.items.append(("line",args,kw))
    def create_oval(self,*args,**kw):self.items.append(("oval",args,kw))
    def create_polygon(self,*args,**kw):self.items.append(("polygon",args,kw))
    def bounds(self):return GrowthChart.bounds(self)
    def view_fit(self):return GrowthChart.view_fit(self)


def test_chart_draws_full_prediction_dates_and_only_observed_estimate(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock,start_utc=datetime(2026,11,6,tzinfo=timezone.utc))
    for i in range(20):
        clock.now=i*.5;run.project(BalanceSnapshot(Decimal(0),"g",True))
    chart=Canvas(run);GrowthChart.redraw(chart)
    assert any("Predicted" in item[2].get("text","") for item in chart.items)
    assert any("Nov" in item[2].get("text","") for item in chart.items) # actual calendar labels, not elapsed seconds
    assert any(item[2].get("dash")== (6,4) for item in chart.items)
    chart.mass_only=True;GrowthChart.redraw(chart)
    assert any("visible points" in item[2].get("text","") for item in chart.items)
    shape=Canvas(run,width=250,height=500);GrowingProfile.redraw(shape)
    assert any(item[0]=="polygon" and item[2].get("dash") for item in shape.items)
    assert any(item[0]=="line" and item[2].get("width")==3 for item in shape.items)


def test_scatter_and_regression_follow_selected_period_as_time_advances(plan):
    points=tuple((i,2*i if i<10 else 4*i-18) for i in range(20))
    run=SimpleNamespace(recent=lambda:points,overview=lambda:(),elapsed_h=8,fit_window_h=6)
    chart=Canvas(run);chart.mass_only=True;chart.fit_window=8
    shown,fit=chart.view_fit()
    assert shown==points[:9] and fit.count==9 and fit.slope_g_h==pytest.approx(2)
    run.elapsed_h=18;chart.fit_window=7
    shown,fit=chart.view_fit()
    assert shown==points[11:19] and fit.count==8 and fit.slope_g_h==pytest.approx(4)
    run.elapsed_h=19;chart.fit_window=19
    _shown,fit=chart.view_fit()
    assert fit.count==20
    # A fixed six-hour backend estimate must not dictate or be changed by this view.
    assert run.fit_window_h==6


def test_mass_panel_draws_one_dot_per_fit_point_and_one_regression_line(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock)
    for i in range(20):
        clock.now=i*.5;run.project(BalanceSnapshot(Decimal(0),"g",True))
    chart=Canvas(run);chart.mass_only=True;chart.fit_window=5
    GrowthChart.redraw(chart)
    dots=[item for item in chart.items if item[0]=="oval"]
    assert len(dots)==chart.last_fit.count==11
    assert not [item for item in chart.items if item[0]=="line" and item[2].get("fill")==TEAL]
    assert len([item for item in chart.items if item[0]=="line" and item[2].get("fill")==BLUE])==1


def test_older_visible_mass_is_available_from_bounded_overview(plan):
    run=SimpleNamespace(recent=lambda:tuple((i,2*i) for i in range(100,120)),
                        overview=lambda:tuple((i,2*i,0,0,0,0) for i in range(120)),elapsed_h=119)
    chart=Canvas(run);chart.mass_only=True;chart.fit_window=109
    shown,fit=chart.view_fit()
    assert len(shown)==fit.count==110 and fit.slope_g_h==pytest.approx(2)
    assert shown[0][0]==10


@pytest.mark.parametrize("value",["NaN","inf","-inf","text","",0,-1,.5,True])
def test_bad_period_is_rejected(value):
    with pytest.raises(ValueError):period_seconds(value)


def test_applying_seconds_changes_only_display_period_and_preserves_last_valid_input():
    statuses=[];refreshes=[];field=SimpleNamespace(value="120")
    panel=SimpleNamespace(period_seconds=SimpleNamespace(get=lambda:field.value),mass_chart=SimpleNamespace(fit_window=6),
        period_status=SimpleNamespace(set=statuses.append),period_feedback=SimpleNamespace(configure=lambda **kwargs:None),
        refresh=lambda:refreshes.append(True))
    assert GrowthDashboard._apply_period(panel)
    assert panel.mass_chart.fit_window==pytest.approx(120/3600)
    assert "120 s" in statuses[-1] and len(refreshes)==1
    field.value="NaN"
    assert GrowthDashboard._apply_period(panel) is False
    assert panel.mass_chart.fit_window==pytest.approx(120/3600) and len(refreshes)==1


def test_display_period_and_point_reduction_cannot_change_session_estimation_or_recorded_samples(tmp_path,plan):
    clock=Clock()
    backend=SessionBackend(tmp_path,temporary=False,history_size=32,monotonic=clock,commit_interval=.01)
    backend.start()
    raw=BalanceSnapshot(Decimal(245),"g",True)
    run=backend.start_growth_demo(plan,clock=clock,baseline_g=245,scenario="Noisy balance")
    reference=DemoGrowthRun(plan,clock=clock,baseline_g=245,scenario="Noisy balance")
    chart=Canvas(run);chart.mass_only=True
    field=SimpleNamespace(value="7200")
    panel=SimpleNamespace(run=run,period_seconds=SimpleNamespace(get=lambda:field.value),mass_chart=chart,
        period_status=SimpleNamespace(set=lambda value:None),period_feedback=SimpleNamespace(configure=lambda **kw:None),
        refresh=lambda:GrowthChart.redraw(chart))
    try:
        for i in range(129):
            clock.now=i/10
            backend.put(DeviceEvent("balance","reading",raw,datetime.now(timezone.utc),clock.now))
            reference.project(raw)
            if i>=100:
                # Exercise the actual Apply handler while acquisition continues.
                field.value=("3600","7200","32400")[i%3]
                acquired=run.recent();outline=run.outline()
                history=backend.history("weight_g");latest=backend.latest("balance")
                accepted=backend.recorder.status.accepted
                assert GrowthDashboard._apply_period(panel)
                for maximum in (8,16,1000):
                    shown=visible_mass_points(run,*chart.bounds(),maximum=maximum)
                    assert len(shown)<=maximum
                assert run.fit_window_h==reference.fit_window_h==6
                assert run.recent()==acquired and run.outline()==outline
                assert backend.latest("balance") is latest and backend.history("weight_g")==history
                assert backend.recorder.status.accepted==accepted
                assert run.outline()==reference.outline()
                assert fit_mass(run.recent(),run.fit_window_h)==fit_mass(reference.recent(),reference.fit_window_h)
        assert len(run.recent())==129 and len(backend.history("weight_g"))==32
    finally:backend.close()
    with sqlite3.connect(backend.recorder.path) as db:
        assert db.execute("SELECT COUNT(*) FROM events WHERE device='balance' AND kind='reading'").fetchone()[0]==129


def test_mouse_cannot_change_mass_chart_period_or_fit():
    run=SimpleNamespace(elapsed_h=10)
    chart=Canvas(run);chart.mass_only=True;chart.fit_window=2;chart._drag=None
    chart.redraw=lambda:pytest.fail("mouse interaction must not redraw/change the regression")
    event=SimpleNamespace(x=200,delta=120)
    GrowthChart._wheel(chart,event);GrowthChart._press(chart,event);GrowthChart._pan(chart,event)
    GrowthChart.zoom(chart,.5);GrowthChart.full(chart);GrowthChart.acquired(chart);GrowthChart.recent(chart)
    assert chart.fit_window==2 and chart.window is None and chart._drag is None
    assert chart.bounds()==(8,10)
    run.elapsed_h=11
    assert chart.bounds()==(9,11)


def test_only_overview_has_mouse_navigation_bindings(monkeypatch):
    from cz_control.gui import growth_display
    events=[]
    monkeypatch.setattr(growth_display.tk.Canvas,"__init__",lambda *args,**kwargs:None)
    monkeypatch.setattr(GrowthChart,"bind",lambda self,event,*args:events.append(event))
    GrowthChart(None,title="Regression",mass_only=True)
    assert events==["<Configure>"]
    events.clear()
    GrowthChart(None,title="Overview")
    assert {"<MouseWheel>","<ButtonPress-1>","<B1-Motion>","<Double-Button-1>"}.issubset(events)


def test_short_period_rescales_vertically_for_milligram_mass_gain():
    points=tuple((i*30/3600,i*.001) for i in range(5))
    run=SimpleNamespace(recent=lambda:points,overview=lambda:(),elapsed_h=120/3600,
                        started_utc=datetime(2026,11,6,tzinfo=timezone.utc))
    chart=Canvas(run);chart.mass_only=True;chart.fit_window=120/3600
    GrowthChart.redraw(chart)
    dots=[item[1] for item in chart.items if item[0]=="oval"]
    assert len(dots)==chart.last_fit.count==5
    assert abs(dots[0][1]-dots[-1][1])>100
    times=[item[2].get("text","") for item in chart.items if item[0]=="text"]
    assert any(text.count(":")==2 for text in times) # second precision on the short time axis


def test_small_mass_change_at_large_offset_has_distinct_tick_labels():
    points=tuple((i*30/3600,200+i*.001) for i in range(5))
    run=SimpleNamespace(recent=lambda:points,overview=lambda:(),elapsed_h=120/3600,
                        started_utc=datetime(2026,11,6,tzinfo=timezone.utc))
    chart=Canvas(run);chart.mass_only=True;chart.fit_window=120/3600
    GrowthChart.redraw(chart)
    ticks=[item[2]["text"] for item in chart.items if item[0]=="text" and item[2].get("anchor")=="w"]
    assert len(ticks)==5 and len(set(ticks))==5
    assert all("." in label for label in ticks)


def test_recent_starting_view_covers_six_hours_instead_of_entire_week(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock)
    chart=Canvas(run);chart.follow_h=6
    assert chart.bounds()==(0,6)
    clock.now=10
    assert chart.bounds()==(4,10)
    chart.show_acquired=True
    assert chart.bounds()==(0,10)


def test_hour_buttons_change_integer_follow_period_and_stop_at_one():
    values=[];follows=[]
    panel=SimpleNamespace(recent_hours=6,recent_label=SimpleNamespace(set=values.append),
                          _follow_recent=lambda:follows.append(panel.recent_hours))
    GrowthDashboard._change_recent_hours(panel,1)
    assert panel.recent_hours==7 and values[-1]=="Last 7 h" and follows[-1]==7
    for _ in range(10):GrowthDashboard._change_recent_hours(panel,-1)
    assert panel.recent_hours==1 and values[-1]=="Last 1 h" and follows[-1]==1
    panel.chart=SimpleNamespace(recent=lambda value:follows.append(value))
    GrowthDashboard._follow_recent(panel)
    assert follows[-1]==1


def test_physical_mode_hides_back_to_plan_and_cannot_invoke_it():
    calls=[]
    panel=SimpleNamespace(plan_button=SimpleNamespace(pack=lambda **kwargs:calls.append("show"),pack_forget=lambda:calls.append("hide")))
    GrowthDashboard.set_simulation(panel,False)
    assert calls==["hide"] and panel.simulation is False
    GrowthDashboard.set_simulation(panel,True)
    assert calls==["hide","show"]
    ControlDashboard._growth_back_to_plan(SimpleNamespace(simulation=False)) # No runtime is accessed or stopped.


def test_profile_displays_height_percentage_and_draws_dashes_over_estimate(plan):
    clock=Clock();run=DemoGrowthRun(plan,clock=clock);clock.now=plan.duration_h*.3
    chart=Canvas(run,width=260,height=500)
    GrowingProfile.redraw(chart)
    assert any("30.0% of planned height"==item[2].get("text") for item in chart.items)
    dashed=next(index for index,item in enumerate(chart.items) if item[0]=="polygon" and item[2].get("dash"))
    assert not any(item[0]=="line" and item[2].get("width")==3 for item in chart.items[dashed+1:])


@pytest.mark.parametrize("name",["","  ","a"*81,"bad\nname","bad\x00name"])
def test_trial_name_requires_short_nonempty_printable_text(name):
    with pytest.raises(ValueError):validate_trial_name(name)


def test_trial_name_identity_is_unique_safe_and_archived_without_resuming(tmp_path,plan):
    import json
    backend=SessionBackend(tmp_path);backend.start()
    run=backend.start_growth_demo(plan,trial_name="  CaWO4: trial / α  ")
    assert run.trial_name=="CaWO4: trial / α"
    assert "/" not in run.log_stem and ":" not in run.log_stem and "CaWO4" in run.log_stem
    other=DemoGrowthRun(plan,trial_name=run.trial_name)
    assert other.run_id!=run.run_id and other.log_stem!=run.log_stem
    backend.end_growth_demo();backend.close()
    with sqlite3.connect(backend.recorder.path) as connection:
        start=json.loads(connection.execute("SELECT payload_json FROM events WHERE kind='demo_started'").fetchone()[0])
        end=json.loads(connection.execute("SELECT payload_json FROM events WHERE kind='demo_ended'").fetchone()[0])
    assert start["trial_name"]==run.trial_name and start["run_id"]==end["run_id"]==run.run_id
    assert start["log_stem"]==run.log_stem


def test_start_dialog_requires_name_and_confirms_the_frozen_plan(monkeypatch,plan):
    from cz_control.gui import growth_workspace as workspace
    from test_translation_widgets import Widget
    widgets=[];variables=[];started=[]
    class Value:
        def __init__(self,value=""):self.value=value;variables.append(self)
        def get(self):return self.value
        def set(self,value):self.value=value
    class FormWidget(Widget):
        def __init__(self,parent=None,**options):super().__init__(parent,**options);widgets.append(self)
        def focus_set(self):pass
        def selection_range(self,*args):pass
    class Dialog(Widget):
        def __init__(self,parent):super().__init__();self.closed=False
        def title(self,*args):pass
        def transient(self,*args):pass
        def resizable(self,*args):pass
        def protocol(self,*args):pass
        def grab_set(self):pass
        def destroy(self):self.closed=True
    monkeypatch.setattr(workspace.tk,"Toplevel",Dialog)
    monkeypatch.setattr(workspace.tk,"StringVar",Value)
    for key in ("Frame","Label","Entry","Button"):monkeypatch.setattr(workspace.ttk,key,FormWidget)
    monkeypatch.setattr(workspace.messagebox,"askyesno",lambda *args,**kwargs:True)
    panel=SimpleNamespace(_demo_available=True,_start_dialog=None,_pending=None,_update=lambda:None,_plan=plan,
        demo_scenario=SimpleNamespace(get=lambda:"Ideal growth"),winfo_toplevel=lambda:None,
        _on_start=lambda *args:started.append(args))
    workspace.GrowthWorkspace._start(panel)
    dialog=panel._start_dialog
    confirm=next(widget.options["command"] for widget in widgets if widget.options.get("text")=="Confirm & start")
    variables[0].set("   ");confirm()
    assert not started and not dialog.closed and variables[1].get()
    variables[0].set("CaWO4 trial A");panel._plan=None;confirm()
    assert started==[(plan,"Ideal growth","CaWO4 trial A")] and dialog.closed


def test_stage_calendar_keeps_multiple_starts_on_one_day_with_distinct_colours():
    from datetime import timedelta
    start=datetime(2026,11,6,10,tzinfo=timezone.utc)
    rows=tuple((str(i),start+timedelta(minutes=i),start+timedelta(minutes=i+1)) for i in range(4))
    events=calendar_start_events(rows)
    assert len(events)==1
    assert [entry[0] for entry in next(iter(events.values()))]==[0,1,2,3]
    assert len(set(GROWTH_STAGE_COLORS))==4


def test_launcher_is_a_terminal_free_finder_bundle_with_quoted_conda_path(tmp_path):
    source=Path(__file__).resolve().parents[2]/"tools"/"create_mac_launcher.py"
    spec=importlib.util.spec_from_file_location("cz_launcher_test",source);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    python=tmp_path/"Conda env"/"python";python.parent.mkdir();python.touch()
    project=tmp_path/"Project with spaces"
    bundle=module.create_launcher(tmp_path/"CZ Control.app",python,project)
    info=plistlib.loads((bundle/"Contents"/"Info.plist").read_bytes())
    assert info["CFBundlePackageType"]=="APPL"
    script=(bundle/"Contents"/"MacOS"/"cz-control").read_text()
    assert "exec '"+str(python)+"' -m cz_control.gui" in script
    assert "Terminal" not in script and "osascript" not in script
