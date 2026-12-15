"""Independent stoichiometric checks for the offline planning engine."""

from dataclasses import replace
import json

import pytest

from cz_control.materials import (
    CRYSTAL_DB, CrystalRecipe, DopantSpec, atom_counts, balance_formulas,
    calculate_precursors, calculate_recipe, dopant_atomic_mass, molar_mass,
    recipe_from_dict, recipe_to_dict, resolve_crystal, validate_recipe,
)


@pytest.mark.parametrize("recipe", list(CRYSTAL_DB.values()), ids=list(CRYSTAL_DB))
def test_templates_conserve_atoms_and_undoped_reaction_mass(recipe):
    validate_recipe(recipe)
    result = calculate_recipe(recipe, molar_mass(recipe.crystal_formula))
    assert result["target_crystal_moles"] == pytest.approx(1)
    reactant_mass = sum(row["mass_g"] for row in result["precursors"])
    product_mass = result["target_crystal_mass_g"] + sum(molar_mass(f) * n for f, n in recipe.byproducts)
    assert reactant_mass == pytest.approx(product_mass)


def test_original_cawo4_doped_calculation_matches_explicit_site_math():
    result = calculate_precursors("scheelite", 10, 1.05, "Yb", 100, 171, .9999, .5)
    host_moles = 10 * 6.06 * 1.05 / molar_mass("CaWO4")
    ion_moles = host_moles * 100 / 1e6 / .5
    oxide_mass = ion_moles / 2 * (2 * dopant_atomic_mass("Yb", 171) + 3 * molar_mass("O")) / .9999
    assert result["dopant"]["weighed_oxide_mass_g"] == pytest.approx(oxide_mass)
    assert result["precursors"][0]["moles"] == pytest.approx(host_moles - ion_moles)
    assert result["precursors"][1]["moles"] == pytest.approx(host_moles)


def test_mass_target_requires_no_density_but_volume_target_does():
    recipe = resolve_crystal("YAG")
    assert recipe.density_g_cm3 is None
    assert calculate_recipe(recipe, 100)["target_crystal_mass_g"] == 100
    with pytest.raises(ValueError, match="density"):
        calculate_recipe(recipe, 10, basis="volume")
    with_density = replace(recipe, density_g_cm3=4.5)
    assert calculate_recipe(with_density, 10, basis="volume")["target_crystal_mass_g"] == 45


@pytest.mark.parametrize("target, reactants, products, expected", [
    ("CaWO4", ["CaCO3", "WO3"], ["CO2"], ([1, 1], [1])),
    ("Y3Al5O12", ["Y2O3", "Al2O3"], [], ([1.5, 2.5], [])),
    ("Fe3O4", ["Fe", "O2"], [], ([3, 2], [])),
    ("LiNbO3", ["Li2CO3", "Nb2O5"], ["CO2"], ([.5, .5], [.5])),
    ("CuSO4(H2O)5", ["CuSO4", "H2O"], [], ([1, 5], [])),
    ("Y0.5Lu2.5Al5O12", ["Y2O3", "Lu2O3", "Al2O3"], [], ([.25, 1.25, 2.5], [])),
    ("Yb[171]2O3", ["Yb[171]", "O2"], [], ([2, 1.5], [])),
])
def test_auto_balance_known_and_custom_compositions(target, reactants, products, expected):
    assert balance_formulas(target, reactants, products) == expected


def test_solver_rejects_missing_gas_ambiguous_or_wrong_side_chemicals():
    with pytest.raises(ValueError, match="cannot balance"):
        balance_formulas("CaWO4", ["CaCO3", "WO3"], [])
    with pytest.raises(ValueError, match="ambiguous"):
        balance_formulas("CaWO4", ["CaO", "CaCO3", "WO3"], ["CO2"])
    with pytest.raises(ValueError, match="zero or negative"):
        balance_formulas("CaWO4", ["CaCO3", "WO3", "CO2"], [])
    with pytest.raises(ValueError, match="cannot balance"):
        balance_formulas("D2O", ["H2O"], [])
    assert atom_counts("D2O")["H"] == 2


def test_fractional_custom_crystal_and_precursor_purity():
    recipe = CrystalRecipe(("mixed garnet",), "Y0.5Lu2.5Al5O12", None,
                           [("Y2O3", .25), ("Lu2O3", 1.25), ("Al2O3", 2.5)],
                           precursor_purities=[1, .5, 1])
    result = calculate_recipe(recipe, molar_mass(recipe.crystal_formula))
    assert result["precursors"][1]["mass_g"] == pytest.approx(2.5 * molar_mass("Lu2O3"))


def test_doping_uses_number_of_sites_and_atoms_in_any_dopant_precursor():
    recipe = resolve_crystal("YAG")
    result = calculate_recipe(recipe, molar_mass(recipe.crystal_formula),
                              dopant=DopantSpec("Yb", 1000, "Yb2O3", "Y", "Y2O3"))
    assert result["dopant"]["dopant_ion_moles_feed"] == pytest.approx(.003)
    assert result["precursors"][0]["moles"] == pytest.approx(1.5 - .0015)
    assert "charge compensation" in " ".join(result["warnings"])
    fluoride = calculate_recipe(resolve_crystal("CaF2"), 100,
                                dopant=DopantSpec("Er", 100, "ErF3", "Ca", "CaF2"))
    assert fluoride["dopant"]["oxide_molar_mass_g_mol"] == pytest.approx(molar_mass("ErF3"))


@pytest.mark.parametrize("spec", [
    DopantSpec("Yb", 100, "Yb2O3", "Na", "Y2O3"),
    DopantSpec("Yb", 100, "Er2O3", "Y", "Y2O3"),
    DopantSpec("Yb", 100, "Yb2O3", "Y", "missing"),
    DopantSpec("Yb", 1e6, "Yb2O3", "Y", "Y2O3"),
    DopantSpec("Yb", 1000, "Yb2O3", "Y", "Y2O3", incorporation=.0001),
    DopantSpec("Yb", 100, "Yb[171]2O3", "Y", "Y2O3", isotope=171),
    DopantSpec("Yb", 100, "Yb2O3", "Y", "Y2O3", isotope=999),
])
def test_invalid_doping_is_rejected(spec):
    with pytest.raises(ValueError):
        calculate_recipe(resolve_crystal("YAG"), 10, dopant=spec)


def test_mixed_host_precursor_cannot_silently_remove_other_cations():
    recipe = CrystalRecipe((), "CaWO4", None, [("CaWO4", 1)])
    with pytest.raises(ValueError, match="other elements"):
        calculate_recipe(recipe, 10, dopant=DopantSpec("Yb", 100, "Yb2O3", "Ca", "CaWO4"))


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_invalid_quantities_never_produce_a_weighing_list(value):
    with pytest.raises(ValueError):
        calculate_recipe(resolve_crystal("CaWO4"), value)
    with pytest.raises(ValueError):
        calculate_recipe(resolve_crystal("CaWO4"), 10, process_factor=value)


@pytest.mark.parametrize("formula", ["", "Foo", "CaWO-4", "H{+}"])
def test_invalid_formulas_are_clear_validation_errors(formula):
    with pytest.raises(ValueError):
        molar_mass(formula)


def test_recipe_json_roundtrip_preserves_formula_reaction_density_and_purities():
    original = replace(resolve_crystal("CaWO4"), precursor_purities=[.999, .99])
    restored = recipe_from_dict(json.loads(json.dumps(recipe_to_dict(original))))
    assert restored == original
    invalid = recipe_to_dict(original)
    invalid["precursors"][0] = ("CaCO3", 2)
    with pytest.raises(ValueError, match="Unbalanced"):
        recipe_from_dict(invalid)


def test_explicit_doped_formula_uses_its_actual_molar_mass():
    recipe = CrystalRecipe((), "Y2.97Yb0.03Al5O12", None,
                           [("Y2O3", 1.485), ("Yb2O3", .015), ("Al2O3", 2.5)])
    result = calculate_recipe(recipe, 100)
    assert sum(row["mass_g"] for row in result["precursors"]) == pytest.approx(100)
