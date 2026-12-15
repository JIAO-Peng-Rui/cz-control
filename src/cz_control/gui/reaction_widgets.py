"""A read-only host equation with ingredient-level hover targets."""

from dataclasses import dataclass
import re
import tkinter as tk
from typing import Callable

from cz_control.materials import CrystalRecipe
from .theme import PANEL, PANEL_2, TEAL, TEXT, text_options
from .typography import BODY_FONT, EQUATION_FONT


_SUBSCRIPTS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def display_formula(formula: str) -> str:
    """Typeset atom/group counts; preserve bracketed isotope mass numbers."""
    return re.sub(r"([A-Za-z)\]])(\d+(?:\.\d+)?)",
                  lambda match: match[1] + match[2].translate(_SUBSCRIPTS), formula)


@dataclass(frozen=True)
class EquationTerm:
    text: str
    formula: str | None = None
    secondary: bool = False


def equation_terms(recipe: CrystalRecipe) -> tuple[EquationTerm, ...]:
    """Coefficients are per host formula unit, exactly as in the recipe/report."""
    terms = []
    for index, (formula, coefficient) in enumerate(recipe.precursors):
        if index:
            terms.append(EquationTerm(" + "))
        prefix = f"{coefficient:.9g} " if coefficient != 1 else ""
        terms.append(EquationTerm(prefix + display_formula(formula), formula))
    terms.extend((EquationTerm("  →  "), EquationTerm(display_formula(recipe.crystal_formula), recipe.crystal_formula)))
    for formula, coefficient in recipe.byproducts:
        prefix = f"{coefficient:.9g} " if coefficient != 1 else ""
        terms.extend((EquationTerm(" + "), EquationTerm(prefix + display_formula(formula), formula)))
    return tuple(terms)


class ReactionEquation(tk.Text):
    def __init__(self, parent, *, on_hover: Callable[[str | None], None]):
        options = text_options(readonly=True)
        options.update(foreground=TEXT, highlightthickness=0)
        super().__init__(parent, height=3, width=12, wrap="word", font=EQUATION_FONT,
                         padx=14, pady=14, cursor="arrow", state="disabled", **options)
        self._on_hover = on_hover
        self._chemical_tags: dict[str, list[str]] = {}
        self._highlighted = None
        self.bind("<Leave>", lambda _event: self._on_hover(None))

    def show_recipe(self, recipe: CrystalRecipe, *, dopant_formula: str = "") -> None:
        terms = list(equation_terms(recipe))
        if dopant_formula:
            terms.extend((EquationTerm("\nDopant feed (separate): ", secondary=True),
                          EquationTerm(display_formula(dopant_formula), dopant_formula, secondary=True)))
        self._show_terms(terms)

    def show_message(self, message: str) -> None:
        self._show_terms((EquationTerm(message, secondary=True),))

    def _show_terms(self, terms) -> None:
        self.configure(state="normal")
        self.delete("1.0", "end")
        for tags in self._chemical_tags.values():
            for tag in tags:
                self.tag_delete(tag)
        self._chemical_tags.clear()
        self._highlighted = None
        self.tag_configure("equation-layout", justify="center", spacing1=6, spacing3=6)
        self.tag_configure("secondary", font=BODY_FONT)
        for index, term in enumerate(terms):
            tags = ("secondary",) if term.secondary else ()
            if term.formula is None:
                self.insert("end", term.text, tags)
                continue
            tag = f"ingredient_{index}"
            self.insert("end", term.text, (*tags, tag))
            self._chemical_tags.setdefault(term.formula, []).append(tag)
            self.tag_bind(tag, "<Enter>", lambda _event, formula=term.formula: self._on_hover(formula))
            self.tag_bind(tag, "<Leave>", lambda _event: self._on_hover(None))
        self.tag_add("equation-layout", "1.0", "end")
        self.configure(state="disabled")

    def highlight(self, formula: str | None) -> None:
        if formula == self._highlighted:
            return
        for tag in self._chemical_tags.get(self._highlighted, ()):
            self.tag_configure(tag, background=PANEL_2, foreground=TEXT, underline=False)
        for tag in self._chemical_tags.get(formula, ()):
            self.tag_configure(tag, background=TEAL, foreground=PANEL, underline=True)
        self._highlighted = formula
