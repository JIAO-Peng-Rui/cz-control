"""Shared light-theme palette and form widgets for every workspace."""

from tkinter import ttk

from .typography import BODY_FONT, BUTTON_FONT, ENTRY_FONT, MONO_FONT, SMALL_FONT, SMALL_BOLD_FONT


BG = "#f3f5f7"
PANEL = "#ffffff"
PANEL_2 = "#ffffff"
BORDER = "#dce2e7"
# Editable field outline: 3.13:1 on white, so a field reads as a field in bright rooms.
FIELD_BORDER = "#87939f"
TEXT = "#1d2935"
MUTED = "#566573"
TEAL = "#006d66"
BLUE = "#245cba"
GREEN = "#18794e"
AMBER = "#97510b"
RED = "#b4233b"
TRACK = "#edf1f4"
HOVER = "#e3eeec"
LOCKED = "#e7ebee"
PROFILE_STAGE_COLORS = ("#dcebf5", "#cbe8e3", "#e2f1ea", "#f6e6ce")
GROWTH_STAGE_COLORS = (BLUE, TEAL, AMBER, "#8256a7")


def tint(color: str, amount: float = 0.88) -> str:
    """Pale surface for a status colour; the colour itself stays the text and outline."""
    return "#" + "".join(f"{round(int(color[i:i + 2], 16) * (1 - amount) + 255 * amount):02x}"
                         for i in (1, 3, 5))


def configure_button_styles(style: ttk.Style, master) -> tuple:
    """One rounded button family for all workspaces, toolbars and dialogs."""
    from .button_styles import install_button_styles
    # normal, hover, pressed, text, focus ring, padding, optional font
    teal = (TEAL, "#066a63", "#055951", PANEL, PANEL)
    palettes = {
        "TButton": (BORDER, "#dce3e9", "#cbd5df", TEXT, BLUE, (12, 7), None),
        "Accent.TButton": (*teal, (12, 7), None),
        "Jog.TButton": (*teal, (6, 10), (BODY_FONT[0], 24, "bold")),
        "Danger.TButton": ("#9e3342", "#892b39", "#742430", PANEL, PANEL, (12, 7), None),
        "Workspace.TButton": (PANEL, "#edf1f4", "#e2e8ed", TEXT, BLUE, (12, 10), None),
        "WorkspaceActive.TButton": ("#dcefeb", "#d0e7e2", "#c2ddd7", TEAL, BLUE, (12, 10), (BODY_FONT[0], 13, "bold")),
        "Help.TButton": (TRACK, HOVER, "#c7dcd9", TEAL, TEAL, (5, 3), None),
    }
    return install_button_styles(style, master, palettes, font=BUTTON_FONT,
                                 disabled_fill=LOCKED, disabled_text=MUTED,
                                 surfaces=(BG, PANEL, PANEL_2, TRACK))


def configure_form_styles(style: ttk.Style) -> None:
    """Explicit state maps prevent Clam's grey/beige defaults leaking through."""
    style.configure("TScale", background=TEAL, troughcolor=TRACK, bordercolor=TRACK,
                    lightcolor=TEAL, darkcolor=TEAL, sliderlength=18, gripcount=0)
    style.map("TScale", background=[("disabled", LOCKED), ("active", TEAL)])
    # Keyboard focus is a two-pixel teal outline, the same as dropdowns.
    style.map("TEntry", fieldbackground=[("disabled", LOCKED), ("readonly", LOCKED)],
              foreground=[("disabled", MUTED), ("readonly", TEXT)],
              bordercolor=[("disabled", BORDER), ("readonly", BORDER), ("focus", TEAL)],
              lightcolor=[("disabled", LOCKED), ("readonly", LOCKED), ("focus", TEAL)])
    style.configure("TCombobox", font=ENTRY_FONT, padding=6, background=PANEL,
                    fieldbackground=PANEL, foreground=TEXT, arrowcolor=MUTED,
                    bordercolor=FIELD_BORDER, lightcolor=PANEL, darkcolor=PANEL,
                    selectbackground=TEAL, selectforeground=PANEL, arrowsize=14)
    style.map("TCombobox",
              fieldbackground=[("disabled", LOCKED), ("readonly", PANEL)],
              background=[("disabled", LOCKED), ("active", PANEL_2), ("readonly", PANEL)],
              foreground=[("disabled", MUTED), ("readonly", TEXT)],
              selectbackground=[("readonly", PANEL)], selectforeground=[("readonly", TEXT)],
              bordercolor=[("disabled", BORDER), ("focus", TEAL), ("active", FIELD_BORDER)],
              lightcolor=[("focus", TEAL), ("readonly", PANEL)],
              darkcolor=[("focus", TEAL), ("readonly", PANEL)],
              arrowcolor=[("disabled", MUTED), ("active", TEAL)])
    style.configure("TNotebook", background=PANEL, borderwidth=0, bordercolor=BORDER,
                    lightcolor=PANEL_2, darkcolor=PANEL_2, tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", font=BUTTON_FONT, padding=(14, 8), background=TRACK,
                    foreground=MUTED, bordercolor=BORDER, lightcolor=TRACK, darkcolor=TRACK,
                    focuscolor=TEAL)
    style.map("TNotebook.Tab", background=[("selected", PANEL_2), ("active", HOVER)],
              foreground=[("selected", TEAL), ("active", TEXT)],
              lightcolor=[("selected", PANEL_2), ("active", HOVER)],
              darkcolor=[("selected", PANEL_2), ("active", HOVER)])
    style.configure("Treeview", rowheight=34, font=MONO_FONT, background=PANEL,
                    fieldbackground=PANEL, foreground=TEXT, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, borderwidth=1, relief="flat")
    style.map("Treeview", background=[("selected", HOVER)], foreground=[("selected", TEXT)])
    style.map("Materials.Treeview", background=[("selected", TEAL)], foreground=[("selected", PANEL)])
    style.configure("Calendar.Treeview", rowheight=30, font=SMALL_FONT)
    style.configure("Calendar.Treeview.Heading", font=SMALL_BOLD_FONT, padding=(8, 5))
    style.configure("Treeview.Heading", background=TRACK, foreground=TEXT, font=BUTTON_FONT,
                    padding=(10, 7), relief="flat", borderwidth=0,
                    bordercolor=TRACK, lightcolor=TRACK, darkcolor=TRACK)
    style.map("Treeview.Heading", background=[("active", HOVER), ("pressed", HOVER)],
              lightcolor=[("active", HOVER)], darkcolor=[("active", HOVER)])
    style.configure("Materials.TCheckbutton", font=BODY_FONT, background=PANEL_2, foreground=TEXT)
    style.map("Materials.TCheckbutton", background=[("active", PANEL_2)])
    style.configure("Help.TButton", font=BUTTON_FONT, padding=(5, 3), foreground=TEAL,
                    background=TRACK, borderwidth=0)
    style.map("Help.TButton", background=[("active", HOVER), ("pressed", HOVER)],
              foreground=[("disabled", MUTED), ("active", TEAL)])
    style.configure("Planning.Horizontal.TScale", background=PANEL_2, troughcolor=TRACK)
    style.map("Planning.Horizontal.TScale", background=[("active", HOVER)])
    # Compact forms retain the same typography, colours and state maps.
    for name in ("Compact.TEntry", "Compact.Locked.TEntry", "Compact.TCombobox"):
        style.configure(name, padding=(7, 5))


def text_options(*, readonly: bool = False) -> dict:
    """Tk Text has no ttk style support; share its complete chrome explicitly."""
    return dict(background=PANEL_2 if readonly else PANEL, foreground=MUTED if readonly else TEXT,
                insertbackground=TEXT, relief="flat", borderwidth=0, highlightthickness=1,
                highlightbackground=BORDER if readonly else FIELD_BORDER, highlightcolor=TEAL,
                selectbackground=TEAL,
                selectforeground=PANEL)
