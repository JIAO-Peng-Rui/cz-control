"""Mass ruler, crucible references and deliberate yield changes; no hardware."""

import json
from types import SimpleNamespace

import pytest

from cz_control.growth_profiles import (build_growth_plan,build_growth_plan_for_mass,
    default_weight_markers,load_growth_profiles)
from cz_control.gui import growth_workspace as ui
from cz_control.gui.growth_workspace import GrowthWorkspace
from cz_control.gui.weight_ruler import WeightRuler,marker_positions,position_weight,ruler_bounds,weight_position


class Value:
    def __init__(self,value):self.value=value
    def get(self):return self.value
    def set(self,value):self.value=value


@pytest.fixture
def profile():return load_growth_profiles()[0]


def test_mass_markers_cover_all_default_crucibles_and_keep_35_fill_choice(profile):
    markers=default_weight_markers(profile)
    assert [marker.crucible for marker in markers]==["35 mm","40 mm","50 mm"]
    assert [marker.fill_percent for marker in markers]==[50,70,70]
    assert [marker.mass_g for marker in markers]==pytest.approx([56.11763144229,117.2732715,229.0520925])
    low,high=ruler_bounds(markers,markers[0].mass_g)
    assert low<markers[0].mass_g<markers[-1].mass_g<high


@pytest.mark.parametrize("width",[400,800,1200])
def test_ruler_mapping_round_trip_and_clamped_pointer(width):
    for weight in (1,53.2024,111.1812,217.1533,275):
        assert position_weight(weight_position(weight,1,275,width),1,275,width)==pytest.approx(weight)
    assert position_weight(-100,1,275,width)==1
    assert position_weight(width+100,1,275,width)==275


def test_low_yield_still_has_valid_positive_ruler_range(profile):
    markers=default_weight_markers(profile,yield_fraction="0.0000001")
    low,high=ruler_bounds(markers,markers[0].mass_g)
    assert 0<low<markers[0].mass_g<markers[-1].mass_g<high


def test_marker_icons_do_not_overlap_when_changed_yield_clusters_weights(profile):
    markers=default_weight_markers(profile,yield_fraction=.01)
    low,high=ruler_bounds(markers,217)
    xs=marker_positions(markers,low,high,800)
    assert all(b-a>=74 for a,b in zip(xs,xs[1:]))
    assert 38<=xs[0]<xs[-1]<=762
    assert weight_position(markers[0].mass_g,low,high,800)!=xs[1]


def test_target_mass_mode_preserves_selected_weight_when_yield_changes(profile):
    a=build_growth_plan_for_mass(profile,"50 mm",100,yield_fraction=.5)
    b=build_growth_plan_for_mass(profile,"50 mm",100,yield_fraction=.25)
    assert a.target_mass_g==pytest.approx(b.target_mass_g)==pytest.approx(100)
    assert a.linear_scale==pytest.approx(b.linear_scale)
    assert b.charge_mass_g==pytest.approx(2*a.charge_mass_g)
    assert b.effective_fill_percent==pytest.approx(2*a.effective_fill_percent)


def test_35_geometric_reference_is_point_seven_but_default_charge_stays_smaller(profile):
    target=profile.volume_ml*profile.density_g_cm3*.7**3
    geometric=build_growth_plan_for_mass(profile,"35 mm",target)
    default=build_growth_plan(profile,"35 mm")
    assert target==pytest.approx(74.5341979504)
    assert geometric.linear_scale==pytest.approx(.7)
    assert geometric.effective_fill_percent==pytest.approx(66.40889506096)
    assert default.fill_percent==50
    assert default.linear_scale<.7


def test_global_ruler_can_reach_large_weights_without_silently_overfilling_small_crucible(profile):
    high=default_weight_markers(profile)[-1].mass_g
    with pytest.raises(ValueError,match="Choose a larger crucible"):
        build_growth_plan_for_mass(profile,"35 mm",high)


@pytest.mark.parametrize("candidate",["0","1.1","NaN","1/0"])
def test_invalid_yield_never_prompts_or_changes_locked_value(monkeypatch,candidate):
    monkeypatch.setattr(ui.messagebox,"askyesno",lambda *args,**kwargs:pytest.fail("invalid yield must not be confirmed"))
    app=SimpleNamespace(fields={"yield_fraction":Value("36.5/70")},_yield_dialog=None)
    with pytest.raises(ValueError):GrowthWorkspace._commit_yield(app,candidate)
    assert app.fields["yield_fraction"].get()=="36.5/70"


@pytest.mark.parametrize("confirm",[False,True])
def test_yield_change_requires_confirmation_and_preserves_target_weight(monkeypatch,confirm):
    questions=[]
    monkeypatch.setattr(ui.messagebox,"askyesno",lambda *args,**kwargs:questions.append(args) or confirm)
    app=SimpleNamespace(fields={"yield_fraction":Value("36.5/70")},_yield_dialog=None,target_weight=Value(111.18))
    assert GrowthWorkspace._commit_yield(app,"0.6") is confirm
    assert len(questions)==1
    assert app.fields["yield_fraction"].get()==("0.6" if confirm else "36.5/70")
    assert app.target_weight.get()==111.18


def test_saved_plan_cannot_silently_change_yield(monkeypatch,tmp_path,profile):
    path=tmp_path/"plan.json"
    path.write_text(json.dumps(build_growth_plan(profile,yield_fraction=.6).to_dict()))
    monkeypatch.setattr(ui.filedialog,"askopenfilename",lambda **kwargs:str(path))
    monkeypatch.setattr(ui.messagebox,"askyesno",lambda *args,**kwargs:False)
    app=SimpleNamespace(fields={"yield_fraction":Value("36.5/70")},
        _apply_inputs=lambda values:pytest.fail("declined load must leave the form untouched"))
    GrowthWorkspace._load(app)
    assert app.fields["yield_fraction"].get()=="36.5/70"


def test_reference_button_selects_exact_35_profile_without_mutating_charge_defaults(profile):
    app=SimpleNamespace(_profiles={profile.name:profile},recipe=Value(profile.name),target_weight=Value(0),
        fields={"crucible":Value("35 mm"),"fill_percent":Value("50"),"density_g_cm3":Value("6.06")})
    GrowthWorkspace._use_reference_profile(app)
    assert app.target_weight.get()==pytest.approx(74.5341979504)
    assert app.fields["fill_percent"].get()=="50"


def test_icon_click_selects_crucible_and_default_fill_then_sets_mass(profile):
    app=SimpleNamespace(_profiles={profile.name:profile},recipe=Value(profile.name),target_weight=Value(0),
        fields={"crucible":Value("50 mm"),"fill_percent":Value("70"),"density_g_cm3":Value("6.06"),
                "yield_fraction":Value("36.5/70")},_pending=None,_loading=False,_update=lambda:None)
    app._apply_inputs=lambda values:GrowthWorkspace._apply_inputs(app,values)
    GrowthWorkspace._select_marker(app,"35 mm")
    assert app.fields["crucible"].get()=="35 mm"
    assert app.fields["fill_percent"].get()=="50"
    assert app.target_weight.get()==pytest.approx(53.2024298089)


def test_ruler_icons_are_clickable_and_pointer_motion_uses_weight(profile):
    markers=default_weight_markers(profile)
    selected=[]
    app=SimpleNamespace(_hits=[(100,168,markers[0])],focus_set=lambda:None,on_crucible=selected.append,
        _dragging=False,minimum=1,maximum=275,winfo_width=lambda:800,variable=Value(217.15))
    app._set=lambda value:WeightRuler._set(app,value)
    WeightRuler._press(app,SimpleNamespace(x=130,y=35))
    assert selected==["35 mm"]
    assert not app._dragging
    assert app.variable.get()==217.15
    WeightRuler._press(app,SimpleNamespace(x=400,y=105))
    assert app._dragging
    assert app.variable.get()==pytest.approx(138)
    WeightRuler._drag(app,SimpleNamespace(x=762,y=105))
    assert app.variable.get()==275


@pytest.mark.parametrize("width",[400,800,1200])
def test_ruler_draws_three_nonoverlapping_icon_targets_and_gram_labels(profile,width):
    labels=[];polygons=[]
    markers=default_weight_markers(profile)
    app=SimpleNamespace(markers=markers,selected="50 mm",variable=Value(markers[-1].mass_g),
        minimum=1,maximum=275,_hits=[],winfo_width=lambda:width,delete=lambda *args:None,
        create_line=lambda *args,**kwargs:None,
        create_text=lambda *args,**kwargs:labels.append(kwargs["text"]),
        create_polygon=lambda *args,**kwargs:polygons.append(args))
    WeightRuler.redraw(app)
    assert len(app._hits)==3
    assert len(polygons)==4 # Three crucibles and the movable target handle.
    assert all(any(marker.crucible==text for text in labels) for marker in markers)
    assert "56.1 g" in labels and "117.3 g" in labels and "229.1 g" in labels
    for (a,b,_marker),(c,d,_other) in zip(app._hits,app._hits[1:]):
        assert 0<a<b<c<d<width
