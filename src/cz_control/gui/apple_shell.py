"""Presentation-only Apple Design study; sessions remain owned by ControlDashboard.

No device I/O, polling, recording, ramp or shutdown logic belongs in this module.
All three workspaces are constructed once and navigation delegates to the
original visibility-only implementation.
"""

import sys
import tkinter as tk
from tkinter import ttk

from .app import ControlDashboard, DualAxisTrendChart
from .growth_display import GrowthDashboard
from .growth_workspace import GrowthWorkspace
from .materials_workspace import MaterialsWorkspace
from .window_layout import manual_layout, startup_layout, windows_desktop
from .theme import BG, BORDER, MUTED, PANEL, TEAL, TEXT, RED
from .typography import BODY_FONT, HEADING_FONT, SMALL_BOLD_FONT, SMALL_FONT, fitted_font


WORKSPACES = {
    "setup": ("Manual setup", "Prepare the furnace and monitor each instrument."),
    "growth": ("Growth control", "Plan the crystal, review timing, and follow a trial."),
    "materials": ("Material prep", "Calculate the charge and review the balanced reaction."),
}


class AppleControlDashboard(ControlDashboard):
    def __init__(self, *args, **kwargs):
        # A visual preview must never probe the connected furnace on launch.
        # Detect devices / Connect physical remain explicit existing actions.
        self._auto_discover = False
        self._sidebar_visible = True
        super().__init__(*args, **kwargs)
        self.title("CZ apple design · Growth Station")
        # macOS Tk can freeze its initial 200×200 placeholder if resizing is
        # disabled before the first map/geometry request has been processed.
        self._size_lock_attempts = 0
        self.after_idle(self._lock_startup_window)

    def _lock_startup_window(self):
        if self._closing:
            return
        size = (self._layout.width, self._layout.height)
        if (self.winfo_width(), self.winfo_height()) != size:
            self.geometry(f"{size[0]}x{size[1]}+{self._layout.x}+{self._layout.y}")
            self._size_lock_attempts += 1
            if self._size_lock_attempts < 10:
                self.after(40, self._lock_startup_window)
            return
        self.resizable(False, False)
        # Lock the selected size, including window-manager zoom/maximise.
        self.minsize(self._layout.width, self._layout.height)
        self.maxsize(self._layout.width, self._layout.height)
        if sys.platform == "darwin":
            try:
                self.tk.call("wm", "attributes", self._w, "-fullscreenbutton", False)
            except tk.TclError:
                pass

    def _configure_style(self):
        super()._configure_style()
        style = ttk.Style(self)
        style.configure("Sidebar.TFrame", background=PANEL)
        style.configure("Sidebar.TLabel", background=PANEL, foreground=MUTED, font=SMALL_FONT)
        style.configure("SidebarTitle.TLabel", background=PANEL, foreground=TEXT,
                        font=(BODY_FONT[0], 18, "bold"))
        style.configure("ToolbarTitle.TLabel", background=BG, foreground=TEXT, font=HEADING_FONT)
        style.configure("ToolbarSubtitle.TLabel", background=BG, foreground=MUTED, font=SMALL_FONT)
        style.configure("TSeparator", background=BORDER)

    def _build_menu(self):
        super()._build_menu()
        menu = self.nametowidget(self.cget("menu"))
        modifier = "Command" if sys.platform == "darwin" else "Control"
        symbol = "⌘" if sys.platform == "darwin" else "Ctrl+"
        view = tk.Menu(menu, tearoff=False)
        for number, (mode, (title, _)) in enumerate(WORKSPACES.items(), 1):
            action = lambda selected=mode: self._switch_workspace(selected)
            view.add_command(label=title, accelerator=f"{symbol}{number}", command=action)
            self.bind(f"<{modifier}-Key-{number}>", lambda _e, f=action: f(), add=True)
        menu.insert_cascade(0, label="View", menu=view)
        session = tk.Menu(menu, tearoff=False)
        session.add_command(label="Connection Setup…", accelerator=f"{symbol},", command=self._open_connection_setup)
        session.add_command(label="Recording Details…", command=self._show_recording)
        self.bind(f"<{modifier}-comma>", lambda _e: self._open_connection_setup(), add=True)
        menu.insert_cascade(1, label="Session", menu=session)

    def _build_window(self):
        maximum_width, maximum_height = self.maxsize()
        width, height = self.winfo_screenwidth(), self.winfo_screenheight()
        desktop = windows_desktop(width, height) if sys.platform == "win32" else None
        self._layout = startup_layout(width, height, maximum_width=maximum_width,
                                      maximum_height=maximum_height, windows=desktop)
        # Replace the main edition's minimum before requesting a smaller,
        # display-specific layout; otherwise Tk silently clamps it to 1240×780.
        self.minsize(1, 1)
        self._sidebar_visible = self._layout.sidebar
        self.geometry(f"{self._layout.width}x{self._layout.height}+{self._layout.x}+{self._layout.y}")
        self._shell = ttk.Frame(self)
        self._shell.pack(fill="both", expand=True)
        self._shell.columnconfigure(1, weight=1)
        self._shell.rowconfigure(0, weight=1)
        self._sidebar = ttk.Frame(self._shell, style="Sidebar.TFrame", padding=(16, 24), width=184)
        if self._sidebar_visible:
            self._sidebar.grid(row=0, column=0, sticky="ns")
        self._sidebar.grid_propagate(False)
        self._sidebar.columnconfigure(0, weight=1)
        # The sidebar is a fixed 184 px. Its labels are measured so they stay
        # on their intended lines at Windows text sizes as well as on a Mac.
        self._sidebar_text = 184 - 2 * 16
        ttk.Label(self._sidebar, text="CZ", style="SidebarTitle.TLabel",
                  font=(BODY_FONT[0], 30, "bold"), foreground=TEAL).grid(row=0, column=0, sticky="w")
        ttk.Label(self._sidebar, text="Growth Station", style="SidebarTitle.TLabel", wraplength=150,
                  font=self._sidebar_font("Growth Station", (BODY_FONT[0], 18, "bold"), minimum=13)).grid(
            row=1, column=0, sticky="w", pady=(2, 4))
        ttk.Label(self._sidebar, text="Apple design edition", style="Sidebar.TLabel", wraplength=150,
                  font=self._sidebar_font("Apple design edition", SMALL_FONT)).grid(
            row=2, column=0, sticky="w", pady=(0, 30))
        # Spend less height on empty margins before giving up a row of cards.
        # Windows has taller font metrics and an in-window menu bar.
        self._short_setup = self._layout.height < (1000 if desktop is not None else 920)
        self._outer_padding = (20, 4, 20, 4) if self._short_setup else (20, 18, 20, 14)
        self._header_gap = 6 if self._short_setup else 18
        root = ttk.Frame(self._shell, padding=self._outer_padding)
        root.grid(row=0, column=1, sticky="nsew")
        # A fixed presentation host prevents child page requests from changing
        # the geometry of other pages during navigation.
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)
        self._view_host = ttk.Frame(root)
        self._view_host.grid(row=2, column=0, sticky="nsew")
        self._view_host.columnconfigure(0, weight=1)
        self._view_host.rowconfigure(0, weight=1)
        self._view_host.grid_propagate(False)
        self._setup_page = ttk.Frame(self._view_host)
        self._setup_page.grid(row=0, column=0, sticky="nsew")
        self._setup_page.columnconfigure(0, weight=3, minsize=300)
        self._setup_page.columnconfigure(1, weight=7)
        self._setup_page.rowconfigure(0, weight=0)
        self._setup_page.rowconfigure(1, weight=1, minsize=100)
        header = self._build_header(root)
        self._build_workspace_selector(root)

        plots = ttk.Frame(self._setup_page)
        plots.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        plots.columnconfigure(0, weight=1)
        plots.rowconfigure(0, weight=1)
        self.process_chart = DualAxisTrendChart(plots, title="Process trend",
                                                left_unit="Generator power (%)", right_unit="Balance weight")
        self.process_chart.grid(row=0, column=0, sticky="nsew")
        controls = ttk.Frame(self._setup_page)
        controls.grid(row=0, column=1, sticky="nsew")
        controls.columnconfigure(0, weight=1)
        power, motion = ttk.Frame(controls), ttk.Frame(controls)
        self._build_generator_card(power, 0, 0)
        self._build_balance_card(power, 0, 1)
        self._build_translation_card(motion, 0, 0)
        self._build_rotation_card(motion, 0, 1)
        log = self._build_log(self._setup_page)
        log.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(12, 0))
        log.rowconfigure(1, weight=1)
        # The log expands into the chart column. Its font's character width
        # must not displace the rightmost controls on Windows.
        self.log_text.configure(height=6, width=1 if desktop is not None else 28)
        self.log_text.grid_configure(sticky="nsew")

        # Measure once before starting workers. Both rows keep the same widgets
        # and callbacks in every layout. Reserve a live generator details line.
        self.update_idletasks()
        # Translation uses a fixed slot to avoid jumping when the mode changes.
        # Include the form's actual height so that Stop fits at Windows DPI.
        form = self.translation_speed.master
        if desktop is not None and form.winfo_reqheight() > self.translation_controls.winfo_reqheight():
            self.translation_controls.configure(height=form.winfo_reqheight())
            self.update_idletasks()
        for column in (0, 1):
            width = max(group.grid_slaves(row=0, column=column)[0].winfo_reqwidth()
                        for group in (power, motion)) + 4
            for group in (power, motion):
                group.columnconfigure(column, weight=1, minsize=width)
                group.rowconfigure(0, weight=1)
        available = (self._layout.height - sum(self._outer_padding[1::2])
                     - self._header_gap - header.winfo_reqheight())
        rows = power.winfo_reqheight() + motion.winfo_reqheight()
        self._manual_layout = manual_layout(available, rows, log.winfo_reqheight() + 12)
        if self._manual_layout == "tabs":
            if desktop is not None:
                # On a small laptop let the chart yield width before cutting
                # off the right edge of the balance and rotation buttons.
                self._setup_page.columnconfigure(0, minsize=220)
            groups = self._manual_groups = ttk.Notebook(controls)
            controls.rowconfigure(0, weight=1)
            groups.grid(row=0, column=0, sticky="nsew")
            groups.add(power, text="Power & balance")
            groups.add(motion, text="Motion")
            # The panels are siblings of the notebook. Windows can otherwise
            # paint the notebook's empty client surface over its selected page.
            groups.lower()
        else:
            power.grid(row=0, column=0, sticky="nsew")
            motion.grid(row=1, column=0, sticky="nsew")
            if self._manual_layout == "beside":
                # Spend the chart's spare height on the log before hiding
                # any controls. Keep the Stop button on the same screen.
                controls.grid_configure(rowspan=2)
                controls.rowconfigure(1, weight=1)
                log.grid_configure(columnspan=1, padx=(0, 14))
                self._setup_page.rowconfigure(0, weight=1)
                self._setup_page.rowconfigure(1, weight=0)
        self._setup_workspace_widgets = [self._setup_page]
        self.materials_workspace = MaterialsWorkspace(self._view_host, compact=self._layout.compact)
        self.growth_workspace = GrowthWorkspace(self._view_host, compact=self._layout.compact,
            materials_result=lambda: self.materials_workspace.calculated_batch,
            on_start=self._start_growth_demo, on_trial=self._show_trial)
        self.growth_workspace.set_demo_available(self.simulation)
        self.growth_dashboard = GrowthDashboard(self._view_host, on_stop=self._end_growth_demo,
            on_plan=self._growth_back_to_plan, simulation=self.simulation, on_trial=self._show_trial)
        for panel in (self.materials_workspace, self.growth_workspace, self.growth_dashboard):
            panel.grid(row=0, column=0, sticky="nsew")
        self._switch_workspace("setup")

    def _sidebar_font(self, text, font, *, minimum=10):
        return fitted_font(self, text, font, self._sidebar_text - 2, minimum=minimum)

    def _build_workspace_selector(self, parent):
        ttk.Label(self._sidebar, text="WORKSPACES", style="Sidebar.TLabel",
                  font=(BODY_FONT[0], 10, "bold")).grid(row=3, column=0, sticky="w", pady=(0, 8))
        nav_parent = self._sidebar if self._sidebar_visible else self._compact_navigation
        for row, (mode, (label, _)) in enumerate(WORKSPACES.items(), 4):
            button = ttk.Button(nav_parent, text=label, width=15 if self._sidebar_visible else 12,
                                command=lambda selected=mode: self._switch_workspace(selected))
            if self._sidebar_visible:
                button.grid(row=row, column=0, sticky="ew", pady=3)
            else:
                button.grid(row=0, column=row-4, padx=(0, 4))
            setattr(self, {"setup": "setup_workspace_button", "growth": "growth_workspace_button",
                           "materials": "materials_workspace_button"}[mode], button)
        # A sidebar is a list: its rows share one leading edge. The compact
        # header row keeps centred labels.
        for name in ("Workspace.TButton", "WorkspaceActive.TButton"):
            ttk.Style(self).configure(name, anchor="w" if self._sidebar_visible else "center")
        ttk.Separator(self._sidebar).grid(row=7, column=0, sticky="ew", pady=(24, 16))
        note = "Independent preview\nSeparate settings & logs"
        ttk.Label(self._sidebar, text=note, style="Sidebar.TLabel", justify="left", wraplength=150,
                  font=self._sidebar_font(note, SMALL_FONT)).grid(row=8, column=0, sticky="w")
        self._sidebar.rowconfigure(9, weight=1)
        keys = ("⌘1  Setup\n⌘2  Growth\n⌘3  Material prep" if sys.platform == "darwin"
                else "Ctrl+1  Setup\nCtrl+2  Growth\nCtrl+3  Material prep")
        ttk.Label(self._sidebar, text=keys, style="Sidebar.TLabel", justify="left", wraplength=150,
                  font=self._sidebar_font(keys, SMALL_FONT)).grid(row=10, column=0, sticky="sw", pady=(18, 0))

    def _build_header(self, parent):
        header = ttk.Frame(parent)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self._header_gap))
        header.columnconfigure(0, weight=1)
        titles = ttk.Frame(header)
        titles.grid(row=0, column=0, rowspan=2 if self._sidebar_visible else 1, sticky="w")
        self._workspace_title = tk.StringVar(value=WORKSPACES["setup"][0])
        self._workspace_subtitle = tk.StringVar(value=WORKSPACES["setup"][1])
        line = ttk.Frame(titles)
        line.pack(anchor="w")
        ttk.Label(line, textvariable=self._workspace_title, style="ToolbarTitle.TLabel").pack(side="left")
        self.generator_header = ttk.Label(line, text="Generator · waiting",
            style="ToolbarSubtitle.TLabel", font=SMALL_BOLD_FONT)
        self.generator_header.pack(side="left", padx=(16, 0))
        if self._sidebar_visible:
            # One line for every workspace: a wrapping subtitle changed the
            # header height, and the content below jumped between workspaces.
            ttk.Label(titles, textvariable=self._workspace_subtitle, style="ToolbarSubtitle.TLabel",
                      wraplength=round(480 * self.winfo_fpixels("1p"))).pack(anchor="w", pady=(3, 0))
        self._compact_navigation = ttk.Frame(header)
        if not self._sidebar_visible:
            self._compact_navigation.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.mode_badge = tk.Label(header, text="", fg=PANEL, font=SMALL_BOLD_FONT, padx=10, pady=5)
        self.mode_badge.grid(row=0, column=1, padx=(12, 10), sticky="e")
        self._refresh_mode_badge()
        self.connection_button = ttk.Button(header, text="Connections…", command=self._open_connection_setup)
        self.connection_button.grid(row=0, column=2, padx=(0, 8))
        self.recording_var = tk.StringVar(value="Recording…")
        self.recording_button = ttk.Button(header, textvariable=self.recording_var, width=17, command=self._show_recording)
        self.recording_button.grid(row=0, column=3)
        self.clock_var = tk.StringVar(value="")
        ttk.Label(header, textvariable=self.clock_var, style="ToolbarSubtitle.TLabel").grid(
            row=1, column=1, columnspan=3, sticky="e", pady=(6, 0))
        self.recording_warning = tk.StringVar()
        self.recording_warning_label = ttk.Label(header, textvariable=self.recording_warning,
            foreground=RED, font=SMALL_BOLD_FONT, wraplength=950)
        self.recording_warning_label.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(3, 0))
        self.recording_warning_label.grid_remove()
        self.growth_lock_var = tk.StringVar()
        self.growth_lock_label = ttk.Label(header, textvariable=self.growth_lock_var,
            foreground=TEAL, font=SMALL_BOLD_FONT, wraplength=950)
        self.growth_lock_label.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(3, 0))
        self.growth_lock_label.grid_remove()
        return header

    def _switch_workspace(self, mode):
        super()._switch_workspace(mode)
        if hasattr(self, "_workspace_title"):
            self._workspace_title.set(WORKSPACES[mode][0])
            self._workspace_subtitle.set(WORKSPACES[mode][1])

