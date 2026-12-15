"""Non-modal explanations shared by Materials and Growth planning."""

import tkinter as tk
from tkinter import ttk

from .theme import text_options
from .typography import BODY_FONT, HEADING_FONT

PLANNING_HELP = """Crucible capacity and charge fill

The three choices are 50 mm (98.175 mL), 40 mm (50.265 mL) and 35 mm
(33.67394626 mL). The legacy table assumes cylindrical internal height equals
diameter. Default charge fill is 70% for 50/40 mm and 50% for 35 mm.

Fill is a solid-crystal-equivalent charge volume. With process factor 1,
70% means the charge could make solid CaWO4 equal to 70% of crucible capacity
if all available host material crystallised, with none left behind or lost.
Powder packing and hot-melt density differ: this is not a measured melt level.

Equivalent charge mass = capacity × fill fraction × crystal density.
Material prep's process factor multiplies this mass once. An imported Material prep
batch already includes that factor; the planner does not apply it again.

Charge-to-crystal yield

The default 0.55 (55%) estimates how much available
CaWO4-equivalent charge becomes grown crystal. It is a planning assumption,
not a measured yield. It does not count the mass of CO2 released from CaCO3
as available crystal, and is not a fraction of the summed precursor weights.
This is the group's empirical planning choice, not a fixed material constant.

Target crystal mass = equivalent charge mass × yield fraction.
The remaining equivalent mass is not incorporated into the planned crystal;
it is not a prediction of the physical liquid volume left in the crucible.
Yield is locked in a grey read-only field. Use Change… and confirm to revise it.
Changing yield keeps the selected crystal weight, and recalculates the charge.
Loading a plan with a different yield also requires confirmation.

Weight slider and cross-section

The slider is a ruler in grams, covering the default 35, 40 and 50 mm weights.
Each clickable crucible icon marks its default fill/yield prediction. With the
default density/yield these are about 56.12 g, 117.27 g and 229.05 g.
Clicking an icon selects that crucible, resets its default fill and selects its
predicted weight. Arrows move by 1 g; Home/End select the ruler's endpoints.
Ruler endpoints describe the planning range, not a validated operating limit.

Charge fill and the weight slider are two views of the same plan. Editing
Charge fill updates the slider weight, profile and stage times; moving the
slider updates Charge fill at the selected crucible, density and yield.
For 40 mm at density 6.06 and yield 0.55, changing 70% to 50% changes the
charge from 213.224 g to 152.303 g and target crystal from 117.273 g to 83.767 g.
There is no separate hidden multiplier in a newly calculated GUI plan.
Older saved plans retain their mass when loaded; their base fill and multiplier
are combined into the displayed charge fill. Reset restores the selected
crucible's default fill (70% for 50/40 mm and 50% for 35 mm).

Increasing target weight scales BOTH charge weight and target crystal weight
at fixed yield. The effective fill cannot exceed 100%; if the selected crucible
is too small, the preview asks for a larger crucible or lower weight instead of
silently changing yield. Every radius and stage length scales together by the
cube root of the mass ratio at the same density; volume scales with length³.
The 20° shoulder and 35° tail half-angles stay fixed relative to the vertical.

For a reference profile: linear scale = (target volume / reference volume)⅓.
Stage time = stage length / 0.7 mm/h. Rotation remains 10 rpm.

Saved calcium-tungstate profile

The saved reference is the legacy 50 mm recipe: neck Ø6 × 21 mm, body Ø25 ×
54.6 mm, shoulder half-angle 20°, tail half-angle 35°, ending in a point.
54.6 mm follows the recorded 78 h × 0.7 mm/h; the printed 54.8 mm conflicts.
The 40 mm recipe's recorded timings support 0.8 linear scaling.
The 35 mm preview is extrapolated; no recorded 35 mm growth was supplied.
The Reference shape button selects the nominal profile scaled by D/50 in every
length and diameter. Thus 35 mm gives exactly 0.7× the 50 mm reference height,
about 74.53 g, and requires about 66.41% charge fill at the default yield.
The 35 mm DEFAULT remains 50% fill: about 56.12 g and 0.637× reference height.
The dashed outline shows the geometric reference, not the default charge yield.
Reset returns to the selected crucible's default-fill prediction at the current yield.

Times, mass and shape are nominal planning predictions. They exclude seed
mass, preparation/cooling time and melt-level/interface-motion corrections.
Prediction and mass-derived widths both currently use circular sections.
The seed c axis is normal to the crucible opening, giving an a–a horizontal
section. Recipe diameters and estimates use the diameter of a circle with
the same area. Individual facets and corners can extend to different widths.
Density and dilute-doping assumptions need review for the actual material.
This workspace previews geometry; it never commands the furnace.
"""


def show_planning_help(parent):
    existing = getattr(parent, "_planning_help", None)
    if existing is not None and existing.winfo_exists():
        existing.lift()
        return
    dialog = tk.Toplevel(parent)
    parent._planning_help = dialog
    dialog.title("Charge fill, yield and crystal geometry")
    dialog.transient(parent.winfo_toplevel())
    dialog.geometry("780x620")
    dialog.minsize(520, 360)
    body = ttk.Frame(dialog, style="Panel.TFrame", padding=16)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    body.rowconfigure(1, weight=1)
    ttk.Label(body, text="From charge to crystal", font=HEADING_FONT, style="Panel.TLabel").grid(
        row=0, column=0, sticky="w", pady=(0, 10))
    text = tk.Text(body, font=BODY_FONT, wrap="word", padx=12, pady=12, **text_options(readonly=True))
    text.grid(row=1, column=0, sticky="nsew")
    text.insert("1.0", PLANNING_HELP)
    text.configure(state="disabled")
    def close():
        parent._planning_help = None
        dialog.destroy()
    ttk.Button(body, text="Close", command=close).grid(row=2, column=0, sticky="e", pady=(10, 0))
    dialog.protocol("WM_DELETE_WINDOW", close)
    dialog.bind("<Escape>", lambda _event: close())
    # Deliberately no grab/wait_window: monitoring and other panels keep working.
