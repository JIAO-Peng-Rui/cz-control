import json
from types import SimpleNamespace

import pytest

from cz_control.gui import app as app_module
from cz_control.gui.app import ControlDashboard
from cz_control.gui.materials_workspace import (
    CRUCIBLE_BASIS, MaterialsWorkspace, calculate_materials, crucible_target, format_material_report,
    read_recipe_document, recipe_document, recipe_from_fields,
)
from cz_control.materials import recipe_to_dict, resolve_crystal


def fields(**changes):
    return {"crystal": "CaWO4", "density": "6.06", "basis": "Volume (cm³)",
            "amount": "10", "factor": "1", "precursors": "CaCO3 | 1 | 100\nWO3 | 1 | 100",
            "byproducts": "CO2 | 1", "dopant": "Yb", "dopant_formula": "Yb2O3",
            "site": "Ca", "host_precursor": "CaCO3", "ppm": "1", "purity": "100",
            "incorporation": "100", "isotope": "", **changes}


def test_custom_mass_batch_needs_no_material_database_or_density():
    result = calculate_materials(fields(crystal="Fe3O4", density="", basis="Mass (g)", amount="100",
                                        precursors="Fe | auto | 100\nO2 | auto | 100", byproducts=""), False)
    assert result["target_crystal_mass_g"] == 100
    assert [row["stoich_coeff"] for row in result["precursors"]] == [3, 2]
    report = format_material_report(result)
    assert "Fe3O4" in report
    assert "Target volume" not in report
    assert "gaseous reactants" in report


def test_units_and_purity_conversion_do_not_change_site_ppm():
    base = calculate_materials(fields(), True)
    diluted = calculate_materials(fields(purity="50", incorporation="50"), True)
    assert diluted["dopant"]["weighed_oxide_mass_g"] == pytest.approx(base["dopant"]["weighed_oxide_mass_g"] * 4)
    assert diluted["dopant"]["target_ppm"] == 1
    by_mass = calculate_materials(fields(basis="Mass (g)", amount="60.6"), True)
    for actual, expected in zip(by_mass["precursors"], base["precursors"]):
        assert actual["formula"] == expected["formula"]
        assert actual["mass_g"] == pytest.approx(expected["mass_g"])


def test_disabled_doping_ignores_unfinished_dopant_fields():
    result = calculate_materials(fields(ppm="unfinished", isotope="none", purity=""), False)
    assert result["dopant"] is None


@pytest.mark.parametrize("overrides", [
    {"amount": "NaN"}, {"density": "0"}, {"basis": "Mass (g)", "amount": "-1"},
    {"density": "", "basis": "Volume (cm³)"}, {"precursors": "CaCO3 | auto\nWO3 | 1"},
    {"precursors": "CaCO3 | 2\nWO3 | 1"}, {"precursors": "CaCO3 | 1 | 101\nWO3 | 1"},
    {"byproducts": ""}, {"precursors": "CaCO3 | 1 | 100 | extra"},
])
def test_invalid_input_never_returns_new_results(overrides):
    with pytest.raises(ValueError):
        calculate_materials(fields(**overrides), False)


def test_fraction_coefficients_and_balance_button_recompute_host_reaction():
    recipe = recipe_from_fields(fields(crystal="LiNbO3", precursors="Li2CO3 | 1/2\nNb2O5 | 1/2", byproducts="CO2 | 1/2"))
    assert recipe.precursors == [("Li2CO3", .5), ("Nb2O5", .5)]
    rebalanced = recipe_from_fields(fields(precursors="CaCO3 | 999\nWO3 | 999"), rebalance=True)
    assert rebalanced.precursors == [("CaCO3", 1), ("WO3", 1)]


def test_report_records_site_purity_isotope_and_empirical_assumptions():
    report = format_material_report(calculate_materials(fields(isotope="171", purity="99.9", factor="1.05"), True))
    for text in ("Ca-site ppm", "171Yb", "99.9%", "1.05", "charge compensation", "undoped host"):
        assert text.lower() in report.lower()


def test_saved_recipe_restores_batch_and_dopant_inputs_without_calculating():
    original_fields = fields(isotope="171", amount="250", basis="Mass (g)")
    recipe = recipe_from_fields(original_fields)
    document = json.loads(json.dumps(recipe_document(recipe, original_fields, True)))
    restored, settings, enabled = read_recipe_document(document)
    assert restored == recipe
    assert settings["amount"] == "250"
    assert settings["isotope"] == "171"
    assert enabled is True
    assert read_recipe_document(recipe_to_dict(recipe))[1:] == ({}, False)
    document["dopant_settings"]["enabled"] = "yes"
    with pytest.raises(ValueError):
        read_recipe_document(document)


class Visible:
    def __init__(self):
        self.visible = False
        self.options = {}

    def grid(self):
        self.visible = True

    def grid_remove(self):
        self.visible = False

    def configure(self, **options):
        self.options.update(options)


def test_workspace_switch_keeps_existing_instruments_and_preserves_materials_form():
    form_values = {"mass": "100"}
    materials = Visible()
    materials.values = form_values
    app = SimpleNamespace(_step_running=False, _workspace_mode="setup",
                          _setup_workspace_widgets=[Visible(), Visible()], growth_workspace=Visible(),
                          materials_workspace=materials, setup_workspace_button=Visible(),
                          growth_workspace_button=Visible(), materials_workspace_button=Visible())
    ControlDashboard._switch_workspace(app, "materials")
    assert materials.visible
    assert not any(widget.visible for widget in app._setup_workspace_widgets)
    ControlDashboard._switch_workspace(app, "setup")
    assert not materials.visible
    assert all(widget.visible for widget in app._setup_workspace_widgets)
    assert materials.values is form_values


def test_workspace_navigation_is_allowed_during_seed_insertion(monkeypatch):
    messages = []
    monkeypatch.setattr(app_module.messagebox, "showinfo", lambda *args: messages.append(args))
    app = SimpleNamespace(_step_running=True, _workspace_mode="setup")
    ControlDashboard._switch_workspace(app, "materials")
    assert app._workspace_mode == "materials"
    assert app._step_running
    assert not messages


def test_editing_inputs_clears_stale_results_and_disables_export():
    flags = []
    deleted = []
    messages = []
    app = SimpleNamespace(
        _result={"old": True}, table=SimpleNamespace(get_children=lambda: ("old-row",), delete=lambda *args: deleted.extend(args)),
        summary=SimpleNamespace(set=lambda text: None), message=SimpleNamespace(set=messages.append),
        message_label=SimpleNamespace(configure=lambda **kw: None), _set_details=lambda text: None,
        copy_button=SimpleNamespace(state=lambda state: flags.extend(state)),
        save_button=SimpleNamespace(state=lambda state: flags.extend(state)),
        _row_formulas={"old-row": "CaCO3"}, equation=SimpleNamespace(highlight=lambda value: None),
        _schedule_reaction_preview=lambda: None,
        ingredient_focus=SimpleNamespace(set=lambda value: None),
    )
    MaterialsWorkspace._invalidate(app)
    assert app._result is None
    assert deleted == ["old-row"]
    assert flags == ["disabled", "disabled"]
    assert app._row_formulas == {}


@pytest.mark.parametrize("diameter, capacity, target", [
    ("50 mm", 98.175, 68.7225), ("40 mm", 50.265, 35.1855),
])
def test_crucible_fill_uses_supplied_capacity_and_ignores_stale_amount(diameter, capacity, target):
    values = fields(basis=CRUCIBLE_BASIS, crucible=diameter, fill_percent="70", amount="999999")
    volume, metadata = crucible_target(values)
    result = calculate_materials(values, False)
    assert volume == target
    assert metadata["capacity_ml"] == capacity
    assert result["volume_cm3"] == target
    assert result["target_crystal_mass_g"] == pytest.approx(target * 6.06)
    assert result["input_amount"] == 70
    assert result["crucible"]["diameter_mm"] == int(diameter.split()[0])


def test_crucible_percentage_defaults_to_70_and_process_factor_is_applied_once():
    values = fields(basis=CRUCIBLE_BASIS, factor="1.05")
    result = calculate_materials(values, False)
    assert result["volume_cm3"] == 68.7225
    assert result["target_crystal_mass_g"] == pytest.approx(68.7225 * 6.06 * 1.05)
    assert result["crucible"]["effective_volume_ml"] == pytest.approx(68.7225 * 1.05)
    report = format_material_report(result)
    for text in ("98.175 mL", "70% = 68.7225 mL", "50 mm diameter", "actual melt"):
        assert text in report


@pytest.mark.parametrize("overrides", [
    {"fill_percent": "0"}, {"fill_percent": "-10"}, {"fill_percent": "100.01"},
    {"fill_percent": "NaN"}, {"fill_percent": ""}, {"fill_percent": "inf"},
    {"fill_percent": "100", "factor": "1.05"}, {"crucible": "60 mm"},
    {"factor": "0"}, {"factor": "inf"},
])
def test_invalid_fill_or_factor_cannot_produce_a_crucible_batch(overrides):
    with pytest.raises(ValueError):
        calculate_materials(fields(**{"basis": CRUCIBLE_BASIS, "crucible": "50 mm", "fill_percent": "70", **overrides}), False)


def test_saved_crucible_batch_restores_diameter_and_percentage():
    values = fields(basis=CRUCIBLE_BASIS, crucible="40 mm", fill_percent="65")
    document = recipe_document(recipe_from_fields(values), values, False)
    _, restored, _ = read_recipe_document(json.loads(json.dumps(document)))
    assert restored["crucible"] == "40 mm"
    assert restored["fill_percent"] == "65"
    assert calculate_materials(fields(**restored), False)["volume_cm3"] == pytest.approx(50.265 * .65)


class Value:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Stateful(Visible):
    def state(self, state):
        self.flags = state


def test_target_volume_updates_readonly_then_manual_mode_unlocks_without_losing_fill():
    app = SimpleNamespace(
        fields={key: Value(value) for key, value in fields(basis=CRUCIBLE_BASIS, crucible="50 mm", fill_percent="70").items()},
        amount_entry=Stateful(), amount_label=Visible(), fill_entry=Stateful(), crucible_selector=Stateful(),
        crucible_summary=Value(),
    )
    MaterialsWorkspace._update_target_inputs(app)
    assert app.fields["amount"].get() == "68.7225"
    assert app.amount_entry.flags == ["readonly"]
    app.fields["crucible"].set("40 mm")
    MaterialsWorkspace._update_target_inputs(app)
    assert app.fields["amount"].get() == "35.1855"
    app.fields["basis"].set("Mass (g)")
    MaterialsWorkspace._update_target_inputs(app)
    assert app.amount_entry.flags == ["!readonly"]
    assert app.fields["fill_percent"].get() == "70"
    assert app.crucible_selector.flags == ["disabled"]
