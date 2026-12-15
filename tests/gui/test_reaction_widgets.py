"""Chemical notation and linked hover behavior without desktop or instruments."""

from types import SimpleNamespace

import pytest

from cz_control.gui.materials_workspace import MaterialsWorkspace, recipe_from_fields
from cz_control.gui.reaction_widgets import ReactionEquation, display_formula, equation_terms
from cz_control.gui.theme import PANEL, PANEL_2, TEAL, TEXT
from cz_control.materials import CRYSTAL_DB, resolve_crystal


def test_equation_shows_the_actual_balanced_calcium_tungstate_recipe():
    terms = equation_terms(resolve_crystal("CaWO4"))
    assert "".join(term.text for term in terms) == "CaCO₃ + WO₃  →  CaWO₄ + CO₂"
    assert [term.formula for term in terms if term.formula] == ["CaCO3", "WO3", "CaWO4", "CO2"]


def test_fractional_coefficients_are_not_turned_into_formula_subscripts():
    recipe = recipe_from_fields(dict(crystal="LiNbO3", density="", precursors="Li2CO3 | 1/2\nNb2O5 | 1/2", byproducts="CO2 | 1/2"))
    assert "".join(term.text for term in equation_terms(recipe)) == "0.5 Li₂CO₃ + 0.5 Nb₂O₅  →  LiNbO₃ + 0.5 CO₂"
    assert display_formula("Ca(OH)2") == "Ca(OH)₂"
    assert display_formula("Yb[171]2O3") == "Yb[171]₂O₃"


@pytest.mark.parametrize("recipe", list(CRYSTAL_DB.values()))
def test_equation_keeps_original_formula_keys_for_every_preset(recipe):
    terms = equation_terms(recipe)
    assert [term.formula for term in terms if term.formula] == [
        *(formula for formula, _ in recipe.precursors), recipe.crystal_formula,
        *(formula for formula, _ in recipe.byproducts)]


class Equation:
    def __init__(self):
        self.text = ""
        self.tags = {}
        self.bindings = {}
        self._chemical_tags = {}
        self._highlighted = None
        self._on_hover = lambda formula: ReactionEquation.highlight(self, formula)

    def configure(self, **kwargs):
        pass

    def delete(self, *args):
        self.text = ""

    def insert(self, _where, text, tags=()):
        self.text += text

    def tag_delete(self, tag):
        self.tags.pop(tag, None)
        self.bindings.pop(tag, None)

    def tag_bind(self, tag, event, callback):
        self.bindings.setdefault(tag, {})[event] = callback

    def tag_configure(self, tag, **options):
        self.tags.setdefault(tag, {}).update(options)

    def tag_add(self, *args):
        pass

    def _show_terms(self, terms):
        ReactionEquation._show_terms(self, terms)


def test_dopant_is_separate_hoverable_feed_and_recipe_changes_clear_old_highlights():
    view = Equation()
    ReactionEquation.show_recipe(view, resolve_crystal("CaWO4"), dopant_formula="Yb2O3")
    assert "Dopant feed (separate): Yb₂O₃" in view.text
    assert view.text.count("→") == 1
    tag = view._chemical_tags["Yb2O3"][0]
    view.bindings[tag]["<Enter>"](None)
    assert view.tags[tag] == {"background": TEAL, "foreground": PANEL, "underline": True}
    view.bindings[tag]["<Leave>"](None)
    assert view.tags[tag] == {"background": PANEL_2, "foreground": TEXT, "underline": False}
    ReactionEquation.show_recipe(view, resolve_crystal("CaWO4"))
    assert "Yb2O3" not in view._chemical_tags
    assert view._highlighted is None


def test_linked_highlight_matches_raw_formula_for_duplicate_and_isotope_rows():
    highlighted, row_tags, details = [], {}, []
    def item(row, option=None, **kwargs):
        if option == "values":
            return ("Yb2O3 (171Yb)", "0.0123", "12.3")
        row_tags[row] = kwargs["tags"]
    app = SimpleNamespace(equation=SimpleNamespace(highlight=highlighted.append),
        _row_formulas={"feed1": "CaCO3", "feed2": "WO3", "dopant": "Yb2O3", "repeat": "CaCO3"},
        ingredient_focus=SimpleNamespace(set=details.append), table=SimpleNamespace(item=item))
    MaterialsWorkspace._highlight_chemical(app, "CaCO3")
    assert row_tags == {"feed1": ("ingredient-hover",), "feed2": (), "dopant": (), "repeat": ("ingredient-hover",)}
    assert "2 matching feed entries highlighted" in details[-1]
    MaterialsWorkspace._highlight_chemical(app, "Yb2O3")
    assert row_tags["dopant"] == ("ingredient-hover",)
    assert row_tags["feed1"] == ()
    assert details[-1] == "Yb₂O₃ → Required feed\n0.0123 g  ·  12.3 mg"
    MaterialsWorkspace._highlight_chemical(app, None)
    assert not any(row_tags.values())


def test_equation_hover_reveals_matching_feed_row_but_does_not_scroll_on_products_or_leave():
    highlighted, seen = [], []
    app = SimpleNamespace(_highlight_chemical=highlighted.append,
        _row_formulas={"row1": "CaCO3", "row2": "WO3"}, table=SimpleNamespace(see=seen.append))
    for formula in ("WO3", "CaWO4", None):
        MaterialsWorkspace._equation_hover(app, formula)
    assert highlighted == ["WO3", "CaWO4", None]
    assert seen == ["row2"]


@pytest.mark.parametrize("result, phrase", [(None, "Calculate materials"), ({}, "Product / byproduct")])
def test_hover_status_explains_missing_quantities_without_inventing_a_mass(result, phrase):
    details = []
    app = SimpleNamespace(equation=SimpleNamespace(highlight=lambda formula: None), _row_formulas={},
        table=None, _result=result, ingredient_focus=SimpleNamespace(set=details.append))
    MaterialsWorkspace._highlight_chemical(app, "CaWO4")
    assert phrase in details[-1]
    assert "CaWO₄" in details[-1]


def test_table_hover_targets_equation_and_header_or_empty_space_clears_highlight():
    hovered = []
    app = SimpleNamespace(_row_formulas={"feed": "WO3"}, _highlight_chemical=hovered.append,
        table=SimpleNamespace(identify_row=lambda y: "feed" if y == 100 else "",
                              identify_region=lambda x, y: "heading" if y == 0 else "cell"))
    for y in (100, 200, 0):
        MaterialsWorkspace._table_hover(app, SimpleNamespace(x=20, y=y))
    assert hovered == ["WO3", None, None]
