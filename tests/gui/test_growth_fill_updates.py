"""Exercise actual Tcl input traces without opening windows or devices."""

from types import MethodType, SimpleNamespace
import tkinter as tk

import pytest

from cz_control.growth_profiles import build_growth_plan, load_growth_profiles, plan_from_document
from cz_control.gui.growth_workspace import GrowthWorkspace


@pytest.fixture
def planner():
    interp=tk.Tcl()
    profile=load_growth_profiles()[0]
    initial=build_growth_plan(profile,"40 mm")
    value=lambda text="":tk.StringVar(master=interp,value=text)
    outputs={name:value() for name in ("weight_label","charge","target","details","summary","status")}
    jobs={}
    rows=[]
    preview=SimpleNamespace(plan=None)
    button=SimpleNamespace(enabled=False)
    def set_preview(plan):preview.plan=plan
    def set_enabled(enabled):button.enabled=enabled
    def after(_delay,callback):
        token=object();jobs[token]=callback;return token
    panel=SimpleNamespace(
        _profiles={profile.name:profile},recipe=value(profile.name),
        fields={key:value(text) for key,text in dict(crucible="40 mm",fill_percent="70",
            yield_fraction="0.55",density_g_cm3="6.06").items()},
        target_weight=tk.DoubleVar(master=interp,value=initial.target_mass_g),
        _plan=None,_pending=None,_loading=False,_target_from_fill=False,_demo_available=True,
        after=after,after_cancel=lambda token:jobs.pop(token,None),
        ruler=SimpleNamespace(set_markers=lambda *_args:None),
        preview=SimpleNamespace(set_plan=set_preview),
        table=SimpleNamespace(get_children=lambda:(),delete=lambda *_args:rows.clear(),
            insert=lambda *args,**kwargs:rows.append(kwargs["values"])),
        _status_label=SimpleNamespace(configure=lambda **kwargs:None),
        save_button=SimpleNamespace(state=lambda *_args:None),
        start_button=SimpleNamespace(set_enabled=set_enabled),**outputs)
    for name in ("_bind_plan_inputs","_schedule","_update","_apply_inputs","_reset_weight","_select_marker",
                 "_use_reference_profile"):
        setattr(panel,name,MethodType(getattr(GrowthWorkspace,name),panel))
    panel._bind_plan_inputs()
    panel._update()
    def flush():
        while jobs:
            token=next(iter(jobs));jobs.pop(token)()
    return SimpleNamespace(panel=panel,flush=flush,jobs=jobs,rows=rows,preview=preview,button=button,
                           interp=interp,profile=profile)


def test_editing_fill_updates_weight_charge_geometry_and_timing(planner):
    panel=planner.panel
    previous=panel._plan
    panel.fields["fill_percent"].set("50")
    planner.flush()
    plan=panel._plan
    assert plan.charge_mass_g==pytest.approx(152.30295)
    assert plan.target_mass_g==pytest.approx(83.7666225)
    assert plan.effective_fill_percent==pytest.approx(50)
    assert plan.mass_factor==pytest.approx(1)
    assert panel.target_weight.get()==pytest.approx(plan.target_mass_g)
    assert planner.preview.plan is plan
    assert panel.charge.get()=="152.303 g"
    assert panel.target.get()=="83.767 g"
    assert "50.00%" in panel.details.get()
    ratio=(50/70)**(1/3)
    assert plan.duration_h/previous.duration_h==pytest.approx(ratio)
    assert plan.stages[2].start_diameter_mm/previous.stages[2].start_diameter_mm==pytest.approx(ratio)
    assert sum(float(row[-1]) for row in planner.rows)==pytest.approx(plan.target_mass_g,abs=.003)
    assert planner.button.enabled
    assert not planner.jobs


def test_typing_fill_is_debounced_and_invalid_edits_disable_start(planner):
    panel=planner.panel
    panel.fields["fill_percent"].set("")
    planner.flush()
    assert panel._plan is None
    assert not planner.button.enabled
    panel.fields["fill_percent"].set("5")
    panel.fields["fill_percent"].set("50")
    assert len(planner.jobs)==1
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(83.7666225)
    assert planner.button.enabled


def test_slider_and_fill_are_synchronized_both_ways_and_reset_uses_default(planner):
    panel=planner.panel
    panel.target_weight.set(130)
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(130)
    assert float(panel.fields["fill_percent"].get())==pytest.approx(panel._plan.effective_fill_percent)
    assert panel._plan.mass_factor==pytest.approx(1)
    panel.fields["fill_percent"].set("50")
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(83.7666225)
    assert panel._plan.mass_factor==pytest.approx(1)
    panel.target_weight.set(90)
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(90)
    expected_fill=90/(50.265*6.06*.55)*100
    assert float(panel.fields["fill_percent"].get())==pytest.approx(expected_fill)
    panel._reset_weight()
    planner.flush()
    assert panel.fields["fill_percent"].get()=="70"
    assert panel._plan.target_mass_g==pytest.approx(117.2732715)


def test_last_explicit_weight_edit_wins_during_debounce(planner):
    panel=planner.panel
    panel.fields["fill_percent"].set("50")
    panel.target_weight.set(90)
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(90)
    panel.target_weight.set(100)
    panel.fields["fill_percent"].set("50")
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(83.7666225)


def test_loading_plan_keeps_its_explicit_weight_and_cancels_pending_fill_edit(planner):
    panel=planner.panel
    panel.fields["fill_percent"].set("50")
    panel._apply_inputs(dict(crucible="35 mm",fill_percent=50,yield_fraction=.55,
                             density_g_cm3=6.06,mass_factor=1.1))
    planner.flush()
    expected=build_growth_plan(planner.profile,"35 mm",mass_factor=1.1)
    assert panel._plan.target_mass_g==pytest.approx(expected.target_mass_g)
    assert panel._plan.effective_fill_percent==pytest.approx(55)
    assert float(panel.fields["fill_percent"].get())==pytest.approx(55)
    assert panel._plan.mass_factor==1
    restored=plan_from_document(panel._plan.to_dict())
    assert restored.fill_percent==pytest.approx(55)
    assert restored.target_mass_g==pytest.approx(expected.target_mass_g)
    assert restored.mass_factor==1
    panel._select_marker("40 mm")
    planner.flush()
    assert panel._plan.effective_fill_percent==pytest.approx(70)
    assert panel._plan.target_mass_g==pytest.approx(117.2732715)


def test_yield_edit_still_preserves_selected_weight(planner):
    panel=planner.panel
    previous=panel._plan
    panel.fields["yield_fraction"].set("0.6")
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(previous.target_mass_g)
    assert panel._plan.charge_mass_g==pytest.approx(previous.target_mass_g/.6)
    assert float(panel.fields["fill_percent"].get())==pytest.approx(70*.55/.6)


def test_slider_can_recover_from_an_unfinished_fill_edit(planner):
    panel=planner.panel
    panel.fields["fill_percent"].set("")
    planner.flush()
    assert panel._plan is None
    panel.target_weight.set(90)
    planner.flush()
    assert panel._plan.target_mass_g==pytest.approx(90)
    assert float(panel.fields["fill_percent"].get())==pytest.approx(panel._plan.fill_percent)
    assert planner.button.enabled


def test_repeated_round_trips_have_no_feedback_jobs_or_accumulating_multiplier(planner):
    panel=planner.panel
    for _ in range(30):
        panel.target_weight.set(90)
        planner.flush()
        fill=panel.fields["fill_percent"].get()
        panel.fields["fill_percent"].set(fill)
        planner.flush()
        assert panel._plan.target_mass_g==pytest.approx(90,abs=1e-8)
        assert panel._plan.mass_factor==1
        assert not planner.jobs


def test_typed_fill_text_is_preserved_and_overcapacity_weight_is_rejected(planner):
    panel=planner.panel
    panel.fields["fill_percent"].set("50.")
    planner.flush()
    assert panel.fields["fill_percent"].get()=="50."
    assert panel.target_weight.get()==pytest.approx(83.7666225)
    panel.target_weight.set(200)  # Above 40 mm capacity at the selected yield.
    planner.flush()
    assert panel._plan is None
    assert not planner.button.enabled
    assert "larger crucible" in panel.status.get()
    panel.fields["fill_percent"].set("100")
    planner.flush()
    assert panel._plan.fill_percent==pytest.approx(100)
    assert panel._plan.mass_factor==1


def test_reference_shape_sets_matching_fill_and_weight_together(planner):
    panel=planner.panel
    panel._select_marker("35 mm")
    planner.flush()
    panel._use_reference_profile()
    planner.flush()
    assert panel._plan.linear_scale==pytest.approx(.7)
    assert panel.target_weight.get()==pytest.approx(74.5341979504)
    assert float(panel.fields["fill_percent"].get())==pytest.approx(66.40889506096)
    assert panel._plan.mass_factor==1
