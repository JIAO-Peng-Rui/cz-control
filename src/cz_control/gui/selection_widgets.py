"""Rounded mode selectors using native ttk radio-button behaviour."""

import sys
import tkinter as tk
from tkinter import ttk

from .typography import BUTTON_FONT
from .theme import TRACK, HOVER, PANEL, LOCKED, TEXT, MUTED, TEAL, BLUE


def configure_mode_selector(style: ttk.Style, master: tk.Misc) -> tuple[tk.PhotoImage, ...]:
    """Keep radio keyboard/state handling while replacing the platform chrome.

    Nine-slice images stretch with the labels; their rounded corners keep the
    same radius. The caller retains the images for the lifetime of the style.
    """
    def rounded(fill: str) -> tk.PhotoImage:
        size, radius = 24, 8
        image = tk.PhotoImage(master=master, width=size, height=size)
        for y in range(size):
            distance = max(radius - y - 0.5, y - (size - radius) + 0.5, 0)
            inset = round(radius - (radius * radius - distance * distance) ** 0.5)
            image.put(fill, to=(inset, y, size - inset, y + 1))
        return image

    track, hover, selected, selected_hover, disabled = (
        rounded(color) for color in (TRACK, HOVER, PANEL, PANEL, LOCKED)
    )
    style.element_create("Mode.track", "image", track, border=9, sticky="nsew")
    style.layout("Mode.TFrame", [("Mode.track", {"sticky": "nsew"})])
    style.configure("Mode.TFrame", background=TRACK, padding=3)

    style.element_create(
        "Mode.segment", "image", track,
        ("disabled", disabled), ("selected", "active", selected_hover),
        ("selected", selected), ("active", hover), border=9,
        # On Windows use the style's padding alone. The rounded image's
        # slice border would otherwise add another 18 px to each segment.
        padding=0 if sys.platform == "win32" else 9, sticky="nsew",
    )
    style.layout("Mode.TRadiobutton", [("Mode.segment", {
        "sticky": "nsew", "children": [("Radiobutton.padding", {
            "sticky": "nsew", "children": [("Radiobutton.focus", {
                "sticky": "nsew", "children": [("Radiobutton.label", {"sticky": "nsew"})],
            })],
        })],
    })])
    style.configure("Mode.TRadiobutton", font=BUTTON_FONT, foreground=MUTED,
                    background=TRACK, padding=(5, 6), anchor="center",
                    borderwidth=0, focuscolor=BLUE)
    style.map("Mode.TRadiobutton",
              foreground=[("disabled", MUTED), ("selected", TEXT), ("active", TEAL)],
              focuscolor=[("selected", TEXT)])
    return track, hover, selected, selected_hover, disabled
