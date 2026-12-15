"""Numerical and persistence checks for the offline geometry workspace."""

from dataclasses import replace
import json
import math
from types import SimpleNamespace

import pytest

from cz_control.crucibles import CRUCIBLES, default_fill_percent
from cz_control.growth_profiles import (
    GrowthProfile, build_growth_plan, finite_number, load_growth_profiles, plan_from_document,
)
from cz_control.gui.growth_workspace import batch_planning_inputs, spaced_labels, ProfilePreview
from cz_control.gui.materials_workspace import MaterialsWorkspace, calculate_materials, crucible_target, CRUCIBLE_BASIS
from cz_control.gui.planning_help import PLANNING_HELP


@pytest.fixture
def profile():
    profiles=load_growth_profiles()
    assert len(profiles)==1
    assert profiles[0].formula=="CaWO4"
    return profiles[0]


def test_saved_profile_reproduces_legacy_geometry_and_preserves_body_discrepancy(profile):
    stages=profile.stages()
    assert [s.length_mm for s in stages] == pytest.approx([21,26.1010354848,54.6,17.8518500843])
    assert [s.duration_h for s in stages] == pytest.approx([30,37.28719355,78,25.50264298])
    assert profile.volume_ml == pytest.approx(35.8582291518)
    assert "54.8" in profile.source_note
    assert profile.stages(.8)[2].length_mm==pytest.approx(43.68)
    assert sum(s.volume_ml for s in profile.stages(.8))/profile.volume_ml==pytest.approx(.512)


@pytest.mark.parametrize("crucible,fill,volume",[("50 mm",70,68.7225),("40 mm",70,35.1855),
    ("35 mm",50,16.83697313)])
def test_all_crucible_defaults_agree_across_materials_and_growth(profile,crucible,fill,volume):
    assert default_fill_percent(crucible)==str(fill)
    result,meta=crucible_target(dict(crucible=crucible,factor="1"))
    assert result==pytest.approx(volume)
    assert meta["fill_percent"]==fill
    plan=build_growth_plan(profile,crucible)
    assert plan.charge_mass_g==pytest.approx(volume*6.06)
    assert plan.yield_fraction==pytest.approx(.55)
    assert plan.target_mass_g/plan.charge_mass_g==pytest.approx(.55)
    assert plan.volume_ml*plan.density_g_cm3==pytest.approx(plan.target_mass_g)
    assert plan.extrapolated is (crucible=="35 mm")


def test_uniform_weight_scaling_uses_cube_root_and_preserves_angles(profile):
    first=build_growth_plan(profile)
    doubled=build_growth_plan(profile,fill_percent=35,mass_factor=2)
    assert doubled.volume_ml==pytest.approx(first.volume_ml)
    larger=build_growth_plan(profile,mass_factor=1.3)
    assert larger.target_mass_g/first.target_mass_g==pytest.approx(1.3)
    assert larger.charge_mass_g/first.charge_mass_g==pytest.approx(1.3)
    k=1.3**(1/3)
    for a,b in zip(first.stages,larger.stages):
        assert b.length_mm/a.length_mm==pytest.approx(k)
        assert b.start_diameter_mm/a.start_diameter_mm==pytest.approx(k)
        assert b.duration_h/a.duration_h==pytest.approx(k)
        assert b.volume_ml/a.volume_ml==pytest.approx(1.3)
    for index,angle in ((1,20),(3,35)):
        s=larger.stages[index]
        recovered=math.degrees(math.atan(abs(s.end_diameter_mm-s.start_diameter_mm)/(2*s.length_mm)))
        assert recovered==pytest.approx(angle)


def test_yield_changes_only_final_crystal_while_density_changes_mass_not_dimensions(profile):
    base=build_growth_plan(profile,yield_fraction=.5)
    lower=build_growth_plan(profile,yield_fraction=.25)
    assert lower.charge_mass_g==base.charge_mass_g
    assert lower.target_mass_g==base.target_mass_g/2
    assert lower.linear_scale/base.linear_scale==pytest.approx(.5**(1/3))
    dense=build_growth_plan(profile,yield_fraction=.5,density_g_cm3=7)
    assert dense.volume_ml==pytest.approx(base.volume_ml)
    assert dense.target_mass_g/base.target_mass_g==pytest.approx(7/6.06)


@pytest.mark.parametrize("changes",[{"yield_fraction":0},{"yield_fraction":1.01},{"yield_fraction":"NaN"},
    {"fill_percent":0},{"fill_percent":101},{"mass_factor":0},{"mass_factor":2},
    {"density_g_cm3":0},{"density_g_cm3":"Infinity"},{"mass_factor":True}])
def test_invalid_plans_do_not_return_geometry(profile,changes):
    with pytest.raises(ValueError):build_growth_plan(profile,**changes)


def test_decimal_fraction_yield_parser_is_safe():
    assert finite_number("36.5/70","yield")==pytest.approx(36.5/70)
    for value in ("1/0","36.5/70/2","nan","__import__('os')",True):
        with pytest.raises(ValueError):finite_number(value,"yield")


def test_saved_plan_round_trip_recomputes_result_instead_of_trusting_saved_geometry(profile):
    plan=build_growth_plan(profile,"35 mm",yield_fraction="36.5/70",mass_factor=1.1)
    data=json.loads(json.dumps(plan.to_dict()))
    data["result"]["target_mass_g"]=-999
    data["result"]["stages"]=[]
    restored=plan_from_document(data)
    assert restored==plan
    data["inputs"]["yield_fraction"]=2
    with pytest.raises(ValueError):plan_from_document(data)


@pytest.mark.parametrize("key,value",[("shoulder_half_angle_deg",90),("tail_half_angle_deg",0),
    ("body_diameter_mm",100),("density_g_cm3","NaN"),("pulling_speed_mm_h",0)])
def test_bad_profile_is_rejected(profile,key,value):
    data=profile.to_dict();data[key]=value
    with pytest.raises(ValueError):GrowthProfile.from_dict(data)


def test_imported_materials_process_factor_and_custom_fill_are_counted_once(profile):
    values=dict(crystal="CaWO4",density="6.06",basis=CRUCIBLE_BASIS,crucible="35 mm",
                fill_percent="50",factor="1.05",precursors="CaCO3 | 1 | 100\nWO3 | 1 | 100",byproducts="CO2 | 1")
    batch=calculate_materials(values,False)
    inputs=batch_planning_inputs(batch,profile,"50 mm")
    assert inputs["crucible"]=="35 mm"
    assert inputs["fill_percent"]==pytest.approx(52.5)
    plan=build_growth_plan(profile,**inputs)
    assert plan.charge_mass_g==pytest.approx(batch["target_crystal_mass_g"])
    assert plan.target_mass_g==pytest.approx(batch["target_crystal_mass_g"]*.55)
    assert sum(item["mass_g"] for item in batch["precursors"])>plan.charge_mass_g  # CO2 is not crystal yield.
    for bad in (None,{**batch,"crystal_formula":"LiNbO3"},{**batch,"target_crystal_mass_g":100000}):
        with pytest.raises(ValueError):batch_planning_inputs(bad,profile,"35 mm")


def test_explicit_materials_crucible_selection_resets_fill_but_saved_custom_value_survives():
    class Value:
        def __init__(self,v):self.v=v
        def get(self):return self.v
        def set(self,v):self.v=v
    app=SimpleNamespace(fields={"crucible":Value("35 mm"),"fill_percent":Value("70")})
    MaterialsWorkspace._choose_crucible(app)
    assert app.fields["fill_percent"].get()=="50"
    # Reading/loading a field is not an explicit ComboboxSelected event.
    app.fields["fill_percent"].set("45")
    assert app.fields["fill_percent"].get()=="45"
    app.fields["crucible"].set("40 mm")
    MaterialsWorkspace._choose_crucible(app)
    assert app.fields["fill_percent"].get()=="70"


def test_hover_help_distinguishes_charge_yield_and_scaled_geometry():
    for text in ("50% for 35 mm","0.55 (55%)","cube root","BOTH charge weight","CO2","0.7 mm/h","extrapolated"):
        assert text in PLANNING_HELP


class Canvas:
    def __init__(self,plan,width=800,height=340):
        self.plan=plan;self.width=width;self.height=height;self.text=[];self.polygons=[]
    def delete(self,*args):self.text=[];self.polygons=[]
    def winfo_width(self):return self.width
    def winfo_height(self):return self.height
    def create_text(self,*args,**options):self.text.append((args,options))
    def create_polygon(self,*args,**options):self.polygons.append((args,options))
    def create_line(self,*args,**options):pass


@pytest.mark.parametrize("crucible",list(CRUCIBLES))
def test_preview_keeps_a_fixed_viewport_while_weight_slider_changes_shape(profile,crucible):
    first=Canvas(build_growth_plan(profile,crucible,mass_factor=.1))
    last=Canvas(build_growth_plan(profile,crucible,mass_factor=1.))
    ProfilePreview.redraw(first);ProfilePreview.redraw(last)
    assert len(first.polygons)==len(last.polygons)==5  # Reference + four stages.
    assert first.polygons[-1]==last.polygons[-1] # Reference is drawn above the selected fill.
    assert first.polygons[0][0]!=last.polygons[0][0]
    names=[options["text"] for coords,options in last.text]
    assert any("20°" in name for name in names)
    assert any("35°" in name for name in names)
    positions=[coords[1] for coords,opts in last.text if opts.get("anchor")=="w" and "°" in opts["text"]]
    assert all(0<y<last.height for y in positions)
    assert all(b-a>=49 for a,b in zip(spaced_labels([1,2,3,4],48,274,49),spaced_labels([1,2,3,4],48,274,49)[1:]))


def test_reference_stays_on_top_when_selected_shape_exceeds_large_crucible_marker(profile):
    preview=Canvas(build_growth_plan(profile,"50 mm",mass_factor=1.2))
    ProfilePreview.redraw(preview)
    assert all(options.get("fill") for _coords,options in preview.polygons[:-1])
    assert preview.polygons[-1][1]["fill"]=="" and preview.polygons[-1][1]["dash"]


def test_growth_workspace_state_survives_navigation_without_runtime_actions():
    from cz_control.gui.app import ControlDashboard
    class View:
        def grid(self):pass
        def grid_remove(self):pass
        def configure(self,**kwargs):pass
    growth=View();growth.user_plan={"crucible":"35 mm","yield":"36.5/70","factor":1.1}
    original=growth.user_plan
    app=SimpleNamespace(_workspace_mode="growth",_setup_workspace_widgets=[View()],growth_workspace=growth,
                        materials_workspace=View(),setup_workspace_button=View(),growth_workspace_button=View(),materials_workspace_button=View())
    for mode in ("materials","setup","growth"):
        ControlDashboard._switch_workspace(app,mode)
    assert growth.user_plan is original
