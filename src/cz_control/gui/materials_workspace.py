"""Offline, formula-based materials planning; never sends device commands."""

from fractions import Fraction
from decimal import Decimal
import json
import math
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from cz_control.materials import (
    CRYSTAL_DB, CrystalRecipe, DopantSpec, balance_formulas, calculate_recipe,
    recipe_from_dict, recipe_to_dict, resolve_crystal, validate_recipe,
)
from cz_control.crucibles import CRUCIBLES, default_fill_percent
from .typography import HEADING_FONT, LEGEND_FONT, MONO_FONT, SMALL_FONT
from .theme import PANEL, PANEL_2, MUTED, TEAL, text_options
from .reaction_widgets import ReactionEquation, display_formula
from .planning_help import show_planning_help


CRUCIBLE_BASIS = "Crucible fill (%)"
INGREDIENT_HINT = "Hover an ingredient or feed row to highlight both.\nReview the reaction before preparing a charge."


def crucible_target(fields: dict[str, str]) -> tuple[float, dict]:
    selection = fields.get("crucible", "50 mm")
    if selection not in CRUCIBLES:
        raise ValueError("Choose the 50 mm, 40 mm or 35 mm crucible.")
    fill = number(fields.get("fill_percent", default_fill_percent(selection)), "target fill (%)")
    if not 0 < fill <= 100:
        raise ValueError("Target fill must be greater than 0 and at most 100%.")
    factor = number(fields["factor"], "process factor")
    if factor <= 0:
        raise ValueError("Process factor must be greater than 0.")
    if Decimal(str(fill)) * Decimal(str(factor)) > 100:
        raise ValueError("Fill × process factor exceeds 100% of the crucible volume. Reduce fill or factor.")
    capacity = CRUCIBLES[selection]
    volume = capacity * Decimal(str(fill)) / 100
    return float(volume), {"diameter_mm": int(selection.split()[0]), "capacity_ml": float(capacity),
                           "fill_percent": fill, "target_volume_ml": float(volume),
                           "effective_volume_ml": float(volume * Decimal(str(factor)))}


def number(raw: str, label: str) -> float:
    try:
        value = float(Fraction(raw.strip()))
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        raise ValueError(f"Enter a finite number for {label}.") from error
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite.")
    return value


def reagent_lines(text: str, *, purities: bool) -> tuple[list[str], list[float | None], list[float]]:
    formulas, coefficients, fractions = [], [], []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) > (3 if purities else 2) or not parts[0]:
            raise ValueError(f"Recipe line {line_number}: use formula | coefficient" + (" | purity (%)" if purities else ""))
        formulas.append(parts[0])
        coefficients.append(None if len(parts) < 2 or parts[1].lower() in {"", "auto"}
                            else number(parts[1], f"coefficient on line {line_number}"))
        fractions.append(number(parts[2], f"purity on line {line_number}") / 100
                         if len(parts) == 3 and parts[2] else 1)
    return formulas, coefficients, fractions


def recipe_from_fields(fields: dict[str, str], *, rebalance: bool = False) -> CrystalRecipe:
    formula = fields["crystal"].strip()
    left, left_values, purities = reagent_lines(fields["precursors"], purities=True)
    right, right_values, _ = reagent_lines(fields.get("byproducts", ""), purities=False)
    values = left_values + right_values
    if rebalance or (values and all(value is None for value in values)):
        left_values, right_values = balance_formulas(formula, left, right)
    elif any(value is None for value in values):
        raise ValueError("Enter all coefficients, leave all as auto, or click Balance reaction.")
    density = fields.get("density", "").strip()
    recipe = CrystalRecipe(
        (fields.get("name", formula),), formula, number(density, "density") if density else None,
        list(zip(left, left_values)), fields.get("note", "Custom stoichiometric recipe."),
        fields.get("host_precursor") or None, byproducts=list(zip(right, right_values)),
        substitution_element=fields.get("site") or None, precursor_purities=purities,
    )
    validate_recipe(recipe)
    return recipe


def calculate_materials(fields: dict[str, str], doped: bool) -> dict:
    # Accept the old form input too, so saved client code can use the same helper.
    recipe = recipe_from_fields(fields) if "precursors" in fields else resolve_crystal(fields["crystal"])
    basis = fields["basis"]
    if basis not in {CRUCIBLE_BASIS, "Volume (cm³)", "Mass (g)"}:
        raise ValueError("Choose crucible fill, volume or mass as the target basis.")
    specification = None
    if doped:
        element = fields["dopant"].strip()
        if not element:
            raise ValueError("Enter a dopant element, or turn off Add dopant.")
        raw_isotope = fields.get("isotope", "").strip()
        try:
            isotope = int(raw_isotope) if raw_isotope else None
        except ValueError as error:
            raise ValueError("Isotope mass number must be an integer or blank.") from error
        specification = DopantSpec(
            element, number(fields["ppm"], "site ppm"), fields.get("dopant_formula", f"{element}2O3").strip(),
            fields.get("site", recipe.substitution_element or "").strip(),
            fields.get("host_precursor", recipe.substitution_precursor or "").strip(), isotope,
            number(fields["purity"], "dopant precursor purity (%)") / 100,
            number(fields["incorporation"], "incorporation (%)") / 100,
        )
    amount, crucible = crucible_target(fields) if basis == CRUCIBLE_BASIS else (number(fields["amount"], "target amount"), None)
    result = calculate_recipe(recipe, amount, basis="mass" if basis == "Mass (g)" else "volume",
                              process_factor=number(fields["factor"], "process factor"), dopant=specification)
    result["input_basis"], result["input_amount"] = basis, crucible["fill_percent"] if crucible else amount
    if crucible:
        result["crucible"] = crucible
    return result


def material_rows(result: dict) -> list[tuple[str, float]]:
    rows = [(item["formula"], item["mass_g"]) for item in result["precursors"]]
    dopant = result["dopant"]
    if dopant:
        formula = dopant["precursor_formula"]
        if dopant["isotope"]:
            formula += f" ({dopant['isotope_label']})"
        rows.append((formula, dopant["weighed_oxide_mass_g"]))
    return rows


BATCH_FIELDS = ("basis", "amount", "factor", "crucible", "fill_percent")
DOPANT_FIELDS = ("dopant", "dopant_formula", "site", "host_precursor", "ppm", "isotope", "purity", "incorporation")


def recipe_document(recipe: CrystalRecipe, fields: dict[str, str], doped: bool) -> dict:
    return {**recipe_to_dict(recipe), "batch_settings": {key: fields[key] for key in BATCH_FIELDS if key in fields},
            "dopant_settings": {"enabled": doped, **{key: fields[key] for key in DOPANT_FIELDS}}}


def read_recipe_document(data: dict) -> tuple[CrystalRecipe, dict[str, str], bool]:
    recipe = recipe_from_dict(data)
    fields = {}
    for group, keys in (("batch_settings", BATCH_FIELDS), ("dopant_settings", DOPANT_FIELDS)):
        settings = data.get(group, {})
        if not isinstance(settings, dict):
            raise ValueError(f"Invalid {group} in recipe file.")
        for key in keys:
            if key in settings:
                if not isinstance(settings[key], str):
                    raise ValueError(f"Recipe setting {key} must be text.")
                fields[key] = settings[key]
    enabled = data.get("dopant_settings", {}).get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("Invalid dopant enabled flag.")
    return recipe, fields, enabled


def format_material_report(result: dict) -> str:
    lines = ["CZ Control · Materials preparation", "", f"Crystal: {result['crystal_formula']}",
             f"Input target: {result['input_amount']:.9g} — {result['input_basis']}",
             f"Process factor: {result['process_factor']:.9g}",
             f"Equivalent host mass including factor: {result['target_crystal_mass_g']:.9g} g",
             f"Host formula amount: {result['target_crystal_moles']:.9g} mol"]
    if result["density_g_cm3"] is not None:
        lines.append(f"User/reference host density: {result['density_g_cm3']:.9g} g/cm³")
    if result["volume_cm3"] is not None:
        lines.append(f"Target volume before process factor: {result['volume_cm3']:.9g} cm³")
    if result.get("crucible"):
        crucible = result["crucible"]
        lines.extend([f"Crucible: {crucible['diameter_mm']} mm diameter; capacity {crucible['capacity_ml']:.9g} mL",
                      f"Target fill: {crucible['fill_percent']:.9g}% = {crucible['target_volume_ml']:.9g} mL",
                      f"Volume including process factor: {crucible['effective_volume_ml']:.9g} mL",
                      "Volume uses the entered crystal density; actual melt and loose-powder volumes may differ."])
    lines.extend(["", "Undoped host reaction (per formula unit):", result["reaction"], "",
                  "Required precursor quantities (purity corrected):"])
    for formula, mass in material_rows(result):
        lines.append(f"  {formula}: {mass:.9g} g  ({mass * 1000:.9g} mg)")
    for precursor in result["precursors"]:
        lines.append(f"  {precursor['formula']} purity: {precursor['purity'] * 100:.9g}%")
    dopant = result["dopant"]
    if dopant:
        lines.extend(["", f"Dopant: {dopant['isotope_label']}, supplied as {dopant['precursor_formula']}",
                      f"Substitution: {dopant['host_element']} sites; reduce {dopant['host_precursor']}",
                      f"Target concentration: {dopant['target_ppm']:.9g} {dopant['ppm_basis']}",
                      f"Dopant precursor purity: {dopant['oxide_purity'] * 100:.9g}%",
                      f"Assumed incorporation: {dopant['incorporation_fraction'] * 100:.9g}%",
                      f"Feed site fraction: {dopant['feed_site_fraction']:.9g}",
                      f"Pure dopant precursor mass: {dopant['pure_oxide_mass_g']:.9g} g",
                      "Host mass uses the undoped molar mass/density (dilute-doping approximation)."])
    lines.extend(["", result["note"], *result["warnings"],
                  "Impurity composition, volatilisation and growth yield are not modeled.",
                  "Any gaseous reactants require a separate supply; the table reports stoichiometric mass only."])
    return "\n".join(lines) + "\n"


class MaterialsWorkspace(ttk.Frame):
    def __init__(self, parent: tk.Misc, *, compact=False) -> None:
        super().__init__(parent, style="Panel.TFrame", padding=8 if compact else 14)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self._result = None
        self._note = ""
        self._report_text = ""
        self._details_dialog = None
        self.details = None
        self._dopant_entries = []
        self._row_formulas: dict[str, str] = {}
        self._reaction_update = None
        defaults = {"crystal": "CaWO4", "density": "6.06", "basis": CRUCIBLE_BASIS, "amount": "68.7225",
                    "crucible": "50 mm", "fill_percent": "70", "factor": "1", "dopant": "Yb", "ppm": "1",
                    "isotope": "", "purity": "100", "incorporation": "100", "dopant_formula": "Yb2O3",
                    "site": "Ca", "host_precursor": "CaCO3"}
        self.fields = {key: tk.StringVar(value=value) for key, value in defaults.items()}
        self.doped = tk.BooleanVar(value=False)

        toolbar = ttk.Frame(self, style="Panel.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        toolbar.columnconfigure(1, weight=1)
        ttk.Label(toolbar, text="Material prep", style="Panel.TLabel", font=HEADING_FONT).grid(
            row=0, column=0, sticky="w", padx=(0, 16))
        self._presets = {f"{recipe.crystal_formula} · {recipe.aliases[-1]}": recipe for recipe in CRYSTAL_DB.values()}
        self.preset = tk.StringVar(value=next(iter(self._presets)))
        chooser = ttk.Combobox(toolbar, textvariable=self.preset, values=(*self._presets, "Custom recipe"),
                               state="readonly", width=30)
        chooser.grid(row=0, column=1, sticky="ew", padx=(0, 10))
        chooser.bind("<<ComboboxSelected>>", self._choose_preset)
        ttk.Button(toolbar, text="Load recipe…", command=self._load_recipe).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(toolbar, text="Save recipe…", command=self._save_recipe).grid(row=0, column=3)

        body = ttk.Frame(self, style="Panel.TFrame")
        body.grid(row=1, column=0, sticky="nsew")
        for column, weight in enumerate((3, 4, 4)):
            body.columnconfigure(column, weight=weight, uniform="materials-columns")
        body.rowconfigure(0, weight=1)
        batch = ttk.Frame(body, style="Card.TFrame", padding=12)
        batch.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        batch.columnconfigure(1, weight=1)
        ttk.Label(batch, text="Batch", style="Section.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        def entry(parent, row, label, key, choices=()):
            ttk.Label(parent, text=label, style="Card.TLabel", font=SMALL_FONT).grid(
                row=row, column=0, sticky="w", padx=(0, 8), pady=3)
            widget = (ttk.Combobox(parent, textvariable=self.fields[key], values=choices, state="readonly", width=13,
                                   style="Compact.TCombobox")
                      if choices else ttk.Entry(parent, textvariable=self.fields[key], width=13, style="Compact.TEntry"))
            widget.grid(row=row, column=1, sticky="ew", pady=3)
            return widget

        entry(batch, 1, "Formula", "crystal")
        entry(batch, 2, "Density (g/cm³)", "density")
        entry(batch, 3, "Target basis", "basis", (CRUCIBLE_BASIS, "Volume (cm³)", "Mass (g)"))
        self.crucible_selector = entry(batch, 4, "Crucible", "crucible", tuple(CRUCIBLES))
        self.crucible_selector.bind("<<ComboboxSelected>>", self._choose_crucible)
        self.fill_entry = entry(batch, 5, "Fill (%)", "fill_percent")
        ttk.Button(batch, text="?", width=3, style="Help.TButton",
                   command=lambda: show_planning_help(self)).grid(row=5, column=2, padx=(5, 0))
        self.amount_label = ttk.Label(batch, text="Volume (cm³)", style="Card.TLabel", font=SMALL_FONT)
        self.amount_label.grid(row=6, column=0, sticky="w", padx=(0, 8), pady=3)
        self.amount_entry = ttk.Entry(batch, textvariable=self.fields["amount"], width=13, style="Compact.TEntry")
        self.amount_entry.grid(row=6, column=1, sticky="ew", pady=3)
        entry(batch, 7, "Process factor", "factor")
        self.crucible_summary = tk.StringVar()
        batch_summary = ttk.Label(batch, textvariable=self.crucible_summary, style="Muted.TLabel",
                                  wraplength=280, font=SMALL_FONT)
        batch_summary.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(10, 6))
        batch_note = ttk.Label(batch, text="Density optional for mass targets.\nMelt/powder volume may differ.",
                               style="Muted.TLabel", font=SMALL_FONT, wraplength=280)
        batch_note.grid(row=9, column=0, columnspan=2, sticky="ew")
        batch.bind("<Configure>", lambda event: [
            label.configure(wraplength=max(180, event.width - 24)) for label in (batch_summary, batch_note)
        ])

        center = ttk.Frame(body, style="Panel.TFrame")
        center.grid(row=0, column=1, sticky="nsew", padx=(0, 10))
        center.columnconfigure(0, weight=1)
        center.rowconfigure(1, weight=1)
        tabs = ttk.Notebook(center, style="Materials.TNotebook")
        tabs.grid(row=1, column=0, sticky="nsew")
        recipe_tab = ttk.Frame(tabs, style="Card.TFrame", padding=12)
        dopant_tab = ttk.Frame(tabs, style="Card.TFrame", padding=12)
        tabs.add(recipe_tab, text="Recipe")
        tabs.add(dopant_tab, text="Dopant")
        recipe_tab.columnconfigure(0, weight=1)
        recipe_tab.rowconfigure(2, weight=3)
        recipe_tab.rowconfigure(4, weight=2)
        ttk.Label(recipe_tab, text="Precursors / reactants", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(recipe_tab, text="formula | coefficient or auto | purity (%)",
                  style="Muted.TLabel", font=SMALL_FONT).grid(row=1, column=0, sticky="w", pady=(3, 6))
        self.precursors = tk.Text(recipe_tab, width=24, height=3, font=MONO_FONT, padx=8, pady=8, **text_options())
        self.precursors.grid(row=2, column=0, sticky="nsew")
        ttk.Label(recipe_tab, text="Byproducts · formula | coefficient", style="Card.TLabel", font=SMALL_FONT).grid(
            row=3, column=0, sticky="w", pady=(10, 6))
        self.byproducts = tk.Text(recipe_tab, width=24, height=2, font=MONO_FONT, padx=8, pady=8, **text_options())
        self.byproducts.grid(row=4, column=0, sticky="nsew")
        ttk.Button(recipe_tab, text="Balance reaction", command=self._balance).grid(row=5, column=0, sticky="ew", pady=(10, 0))

        for column in (0, 1):
            dopant_tab.columnconfigure(column, weight=1, uniform="dopant-fields")
        ttk.Checkbutton(dopant_tab, text="Add substitutional dopant", variable=self.doped,
                        style="Materials.TCheckbutton", command=self._toggle_dopant).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        for index, (label, key) in enumerate((("Element", "dopant"), ("Precursor", "dopant_formula"),
                                            ("Host element", "site"), ("Host precursor", "host_precursor"),
                                            ("Site ppm", "ppm"), ("Isotope", "isotope"),
                                            ("Purity (%)", "purity"), ("Incorporation (%)", "incorporation"))):
            row, column = divmod(index, 2)
            ttk.Label(dopant_tab, text=label, style="Card.TLabel", font=SMALL_FONT).grid(
                row=1 + row * 2, column=column, sticky="w", padx=(0, 8), pady=(3, 2))
            widget = ttk.Entry(dopant_tab, textvariable=self.fields[key], width=12, style="Compact.TEntry")
            widget.grid(row=2 + row * 2, column=column, sticky="ew", padx=(0, 8 if column == 0 else 0), pady=(0, 5))
            self._dopant_entries.append(widget)
        dopant_note = ttk.Label(dopant_tab, text="Blank isotope = natural abundance.\nSite ppm counts the selected host element.",
                                style="Muted.TLabel", font=SMALL_FONT, wraplength=300)
        dopant_note.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        dopant_tab.bind("<Configure>", lambda event: dopant_note.configure(wraplength=max(180, event.width - 24)))

        output = ttk.Frame(body, style="Card.TFrame", padding=12)
        output.grid(row=0, column=2, sticky="nsew")
        output.columnconfigure(0, weight=1)
        output.rowconfigure(3, weight=1)
        ttk.Label(output, text="Required feed", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.summary = tk.StringVar(value="— g")
        ttk.Label(output, textvariable=self.summary, style="Metric.TLabel").grid(
            row=1, column=0, sticky="w", pady=(8, 3))
        caption = ttk.Label(output, text="Equivalent host mass, including factor", style="Muted.TLabel", wraplength=320)
        caption.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self.table = ttk.Treeview(output, columns=("chemical", "grams", "milligrams"), show="headings",
                                  height=4, style="Materials.Treeview", selectmode="none")
        for key, title, width in (("chemical", "Precursor", 105), ("grams", "Mass (g)", 110), ("milligrams", "Mass (mg)", 110)):
            self.table.heading(key, text=title)
            self.table.column(key, width=width, minwidth=85, anchor="w" if key == "chemical" else "e")
        self.table.grid(row=3, column=0, sticky="nsew")
        self.table.tag_configure("ingredient-hover", background=TEAL, foreground=PANEL, font=LEGEND_FONT)
        self.table.bind("<Motion>", self._table_hover)
        self.table.bind("<Leave>", lambda _event: self._highlight_chemical(None))
        self.ingredient_focus = tk.StringVar(value=INGREDIENT_HINT)
        # Fixed height and width keep the card stable as hover details change.
        note = tk.Label(output, textvariable=self.ingredient_focus, background=PANEL_2, foreground=TEAL,
                        font=SMALL_FONT, wraplength=320, anchor="nw", justify="left", height=3, width=1)
        note.grid(row=4, column=0, sticky="ew", pady=(10, 8))
        ttk.Button(output, text="Full report & assumptions…", command=self._show_details).grid(row=5, column=0, sticky="ew")
        output.bind("<Configure>", lambda event: [
            label.configure(wraplength=max(180, event.width - 24)) for label in (caption, note)
        ])

        reaction = ttk.Frame(center, style="Card.TFrame", padding=(12, 10))
        reaction.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        reaction.columnconfigure(0, weight=1)
        ttk.Label(reaction, text="Reaction", style="Section.TLabel", anchor="center").grid(
            row=0, column=0, sticky="ew", pady=(0, 4))
        self.reaction_caption = tk.StringVar(value="Host reaction")
        reaction_label = ttk.Label(reaction, textvariable=self.reaction_caption, style="Card.TLabel",
                                   font=SMALL_FONT, wraplength=350, anchor="center", justify="center")
        reaction_label.grid(row=1, column=0, sticky="ew")
        reaction.bind("<Configure>", lambda event: reaction_label.configure(wraplength=max(200, event.width - 24)))
        self.equation = ReactionEquation(reaction, on_hover=self._equation_hover)
        if compact:
            self.equation.configure(height=2, pady=5)
            reaction_label.grid_remove()
            reaction.winfo_children()[0].grid_remove()
        self.equation.grid(row=2, column=0, sticky="ew")

        footer = ttk.Frame(self, style="Panel.TFrame")
        footer.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        footer.columnconfigure(0, weight=1)
        self.message = tk.StringVar()
        self.message_label = ttk.Label(footer, textvariable=self.message, style="Panel.TLabel",
                                        wraplength=1040, foreground=MUTED, font=SMALL_FONT)
        self.message_label.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        ttk.Button(footer, text="Calculate materials", style="Accent.TButton", command=self._calculate).grid(
            row=1, column=0, sticky="w")
        self.copy_button = ttk.Button(footer, text="Copy report", command=self._copy, state="disabled")
        self.copy_button.grid(row=1, column=1, padx=(8, 8))
        self.save_button = ttk.Button(footer, text="Save report…", command=self._save, state="disabled")
        self.save_button.grid(row=1, column=2)
        footer.bind("<Configure>", lambda event: self.message_label.configure(wraplength=max(240, event.width)))
        for variable in self.fields.values():
            variable.trace_add("write", self._invalidate)
        for key in ("basis", "crucible", "fill_percent", "factor"):
            self.fields[key].trace_add("write", self._update_target_inputs)
        for editor in (self.precursors, self.byproducts):
            editor.bind("<<Modified>>", self._recipe_edited)
        self._apply_recipe(next(iter(self._presets.values())))
        self._toggle_dopant()
        self._update_target_inputs()

    def _update_target_inputs(self, *_args):
        basis = self.fields["basis"].get()
        use_crucible = basis == CRUCIBLE_BASIS
        self.crucible_selector.state(["!disabled", "readonly"] if use_crucible else ["disabled"])
        self.fill_entry.state(["!disabled"] if use_crucible else ["disabled"])
        self.amount_entry.configure(style="Compact.Locked.TEntry" if use_crucible else "Compact.TEntry")
        self.amount_entry.state(["readonly"] if use_crucible else ["!readonly"])
        self.amount_label.configure(text="Mass (g)" if basis == "Mass (g)" else "Volume (cm³)")
        if not use_crucible:
            self.crucible_summary.set("Enter the target amount directly.")
            return
        try:
            volume, details = crucible_target({key: value.get() for key, value in self.fields.items()})
            text = f"{volume:.9g}"
            if self.fields["amount"].get() != text:
                self.fields["amount"].set(text)
            self.crucible_summary.set(
                f"Capacity {details['capacity_ml']:.6g} mL · {details['fill_percent']:.6g}% fill.\n"
                f"With factor: {details['effective_volume_ml']:.9g} mL.")
        except ValueError as error:
            if self.fields["amount"].get():
                self.fields["amount"].set("")
            self.crucible_summary.set(str(error))

    @property
    def calculated_batch(self):
        return self._result

    def _choose_crucible(self, _event=None):
        # Only an explicit user choice resets the fill. Loading a saved custom
        # fill uses StringVar.set and therefore retains the stored percentage.
        self.fields["fill_percent"].set(default_fill_percent(self.fields["crucible"].get()))

    def _field_values(self):
        return {**{key: value.get() for key, value in self.fields.items()},
                "precursors": self.precursors.get("1.0", "end-1c"),
                "byproducts": self.byproducts.get("1.0", "end-1c"), "note": self._note}

    def _recipe_edited(self, event):
        if event.widget.edit_modified():
            self._invalidate()
            event.widget.edit_modified(False)

    def _apply_recipe(self, recipe):
        self.fields["crystal"].set(recipe.crystal_formula)
        self.fields["density"].set(str(recipe.density_g_cm3) if recipe.density_g_cm3 is not None else "")
        self.fields["site"].set(recipe.substitution_element or "")
        self.fields["host_precursor"].set(recipe.substitution_precursor or "")
        if recipe.density_g_cm3 is None:
            self.fields["basis"].set("Mass (g)")
        self._note = recipe.note
        self._write_reagents(recipe)

    def _write_reagents(self, recipe):
        purities = recipe.precursor_purities or [1] * len(recipe.precursors)
        self.precursors.delete("1.0", "end")
        self.precursors.insert("1.0", "\n".join(f"{formula} | {coefficient:.16g} | {purity * 100:.12g}"
                                                 for (formula, coefficient), purity in zip(recipe.precursors, purities)))
        self.byproducts.delete("1.0", "end")
        self.byproducts.insert("1.0", "\n".join(f"{formula} | {coefficient:.16g}" for formula, coefficient in recipe.byproducts))
        self.precursors.edit_modified(False)
        self.byproducts.edit_modified(False)
        self._invalidate()

    def _choose_preset(self, _event=None):
        if self.preset.get() == "Custom recipe":
            self._note = "Custom stoichiometric recipe."
            self._invalidate()
        else:
            self._apply_recipe(self._presets[self.preset.get()])

    def _toggle_dopant(self):
        for widget in self._dopant_entries:
            widget.state(["!disabled"] if self.doped.get() else ["disabled"])
        self._invalidate()

    def _invalidate(self, *_args):
        self._result = None
        children = self.table.get_children()
        if children:
            self.table.delete(*children)
        self._row_formulas.clear()
        self.equation.highlight(None)
        self.ingredient_focus.set(INGREDIENT_HINT)
        self._schedule_reaction_preview()
        self.summary.set("— g")
        self.message.set("Calculate to update quantities. Edited recipes must have a balanced host reaction.")
        self.message_label.configure(foreground=MUTED)
        self._set_details("")
        self.copy_button.state(["disabled"])
        self.save_button.state(["disabled"])

    def _schedule_reaction_preview(self):
        if self._reaction_update is not None:
            self.after_cancel(self._reaction_update)
        self._reaction_update = self.after(180, self._refresh_reaction_preview)

    def _refresh_reaction_preview(self):
        self._reaction_update = None
        try:
            recipe = recipe_from_fields(self._field_values())
        except (ValueError, OverflowError, TypeError):
            self.reaction_caption.set("Enter a valid, balanced recipe")
            self.equation.show_message("Complete the recipe, then use Balance reaction if needed.")
            return
        self._show_reaction(recipe)

    def _show_reaction(self, recipe):
        dopant = self.fields["dopant_formula"].get().strip() if self.doped.get() else ""
        self.reaction_caption.set("Balanced host · linked to Required feed")
        self.equation.show_recipe(recipe, dopant_formula=dopant)

    def _highlight_chemical(self, formula):
        self.equation.highlight(formula)
        matches = []
        for row, chemical in self._row_formulas.items():
            self.table.item(row, tags=("ingredient-hover",) if chemical == formula else ())
            if chemical == formula:
                matches.append(row)
        if formula is None:
            detail = INGREDIENT_HINT
        elif len(matches) == 1:
            values = self.table.item(matches[0], "values")
            detail = f"{display_formula(formula)} → Required feed\n{values[1]} g  ·  {values[2]} mg"
        elif matches:
            detail = f"{display_formula(formula)} → Required feed\n{len(matches)} matching feed entries highlighted."
        elif self._result is None:
            detail = f"{display_formula(formula)}\nCalculate materials to see matching feed quantities."
        else:
            detail = f"{display_formula(formula)}\nProduct / byproduct: no weighed feed entry."
        self.ingredient_focus.set(detail)

    def _equation_hover(self, formula):
        self._highlight_chemical(formula)
        # Bring an ingredient into view even in a long, custom feed table.
        row = next((row for row, chemical in self._row_formulas.items() if chemical == formula), None)
        if row is not None:
            self.table.see(row)

    def _table_hover(self, event):
        row = self.table.identify_row(event.y) if self.table.identify_region(event.x, event.y) == "cell" else ""
        self._highlight_chemical(self._row_formulas.get(row))

    def _set_details(self, text):
        self._report_text = text
        if self.details is not None:
            self.details.configure(state="normal")
            self.details.delete("1.0", "end")
            self.details.insert("1.0", text or "Calculate materials to view the full report.\n\n"
                                "Recipe coefficients are per one target formula unit.\n"
                                "Site ppm counts all atoms of the chosen host element.\n"
                                "Reaction feasibility and charge compensation need chemical review.")
            self.details.configure(state="disabled")

    def _show_details(self):
        if self._details_dialog is not None:
            self._details_dialog.lift()
            return
        dialog = tk.Toplevel(self)
        self._details_dialog = dialog
        dialog.title("Material prep · Full report & assumptions")
        dialog.transient(self.winfo_toplevel())
        width = min(900, max(600, self.winfo_screenwidth() - 100))
        height = min(680, max(400, self.winfo_screenheight() - 150))
        dialog.geometry(f"{width}x{height}")
        dialog.minsize(560, 360)
        body = ttk.Frame(dialog, style="Panel.TFrame", padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        ttk.Label(body, text="Calculation details & assumptions", style="Panel.TLabel",
                  font=HEADING_FONT).grid(row=0, column=0, sticky="w", pady=(0, 12))
        self.details = tk.Text(body, wrap="word", font=MONO_FONT, padx=12, pady=12,
                               state="disabled", **text_options(readonly=True))
        self.details.grid(row=1, column=0, sticky="nsew")
        self._set_details(self._report_text)

        def close():
            self.details = None
            self._details_dialog = None
            dialog.destroy()

        ttk.Button(body, text="Close", command=close).grid(row=2, column=0, sticky="e", pady=(12, 0))
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.bind("<Escape>", lambda _event: close())

    def _error(self, error):
        self.message.set(str(error))
        self.message_label.configure(foreground="#9e3342")

    def _balance(self):
        self._invalidate()
        try:
            recipe = recipe_from_fields(self._field_values(), rebalance=True)
            self._write_reagents(recipe)
            self.message.set("Host reaction balanced. Review the route, then calculate the batch.")
        except (ValueError, OverflowError, TypeError) as error:
            self._error(error)

    def _calculate(self):
        self._invalidate()
        try:
            result = calculate_materials(self._field_values(), self.doped.get())
        except (ValueError, OverflowError, TypeError) as error:
            self._error(error)
            return
        self._result = result
        if self._reaction_update is not None:
            self.after_cancel(self._reaction_update)
            self._reaction_update = None
        self._show_reaction(recipe_from_dict(result["recipe"]))
        self.summary.set(f"{result['target_crystal_mass_g']:.3f} g")
        rows = material_rows(result)
        for index, (formula, mass) in enumerate(rows):
            row = self.table.insert("", "end", values=(formula, f"{mass:.9g}", f"{mass * 1000:.9g}"))
            self._row_formulas[row] = (result["precursors"][index]["formula"]
                if index < len(result["precursors"]) else result["dopant"]["precursor_formula"])
        self.message.set(f"Total precursor mass: {sum(mass for _, mass in rows):.9g} g. "
                         "Byproducts, purity corrections and doping can change the total relative to the host mass.")
        self._set_details(format_material_report(result))
        self.copy_button.state(["!disabled"])
        self.save_button.state(["!disabled"])

    def _copy(self):
        if self._result is not None:
            self.clipboard_clear()
            self.clipboard_append(format_material_report(self._result))

    def _save(self):
        if self._result is None:
            return
        path = filedialog.asksaveasfilename(parent=self, title="Save materials report", initialfile="materials-report.txt",
                                          defaultextension=".txt", filetypes=[("Text report", "*.txt")])
        if path:
            try:
                Path(path).write_text(format_material_report(self._result), encoding="utf-8")
            except OSError as error:
                messagebox.showerror("Could not save report", str(error), parent=self)

    def _save_recipe(self):
        try:
            recipe = recipe_from_fields(self._field_values())
        except (ValueError, TypeError) as error:
            self._error(error)
            return
        path = filedialog.asksaveasfilename(parent=self, title="Save reusable recipe", initialfile="crystal-recipe.json",
                                          defaultextension=".json", filetypes=[("Crystal recipe", "*.json")])
        if path:
            try:
                document = recipe_document(recipe, self._field_values(), self.doped.get())
                Path(path).write_text(json.dumps(document, indent=2), encoding="utf-8")
            except OSError as error:
                messagebox.showerror("Could not save recipe", str(error), parent=self)

    def _load_recipe(self):
        path = filedialog.askopenfilename(parent=self, title="Load reusable recipe", filetypes=[("Crystal recipe", "*.json")])
        if path:
            try:
                recipe, fields, doped = read_recipe_document(json.loads(Path(path).read_text(encoding="utf-8")))
                self.preset.set("Custom recipe")
                self._apply_recipe(recipe)
                for key, value in fields.items():
                    self.fields[key].set(value)
                self.doped.set(doped)
                self._toggle_dopant()
            except (OSError, ValueError, TypeError) as error:
                messagebox.showerror("Could not load recipe", str(error), parent=self)
