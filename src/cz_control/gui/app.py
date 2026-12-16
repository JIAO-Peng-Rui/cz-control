"""Tk desktop dashboard for the crystal-growth control package."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from queue import Empty, Queue
from threading import Event, Thread
import sys
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Iterable

from cz_control.devices.translation import MotionProfile, ReferenceUpdate
from cz_control.devices.translation.limit_safety import LimitStatus

from .connection_help import translation_network_help
from .discovery import DEFAULT_TRANSLATION_HOST, DiscoveredDevices, discover_devices
from .runtime import (
    BalanceSnapshot,
    DeviceEvent,
    DeviceWorker,
    GeneratorRuntime,
    GeneratorReviewRequired,
    GeneratorSnapshot,
    RotationSnapshot,
    TimeSeries,
    TranslationSnapshot,
    set_rotation_speed_and_readback,
)
from .settings import (
    TRANSLATION_MAXIMUM_MM,
    TRANSLATION_MINIMUM_MM,
    save_translation_limits,
    save_connection_addresses,
)
from .translation_widgets import TranslationRuler
from .balance_widgets import BalanceDial
from .step_dialog import StepSetupDialog
from .limit_setup import LimitSetupDialog
from .step_insertion import StepFeedback, StepPermit, StepPlan, StepProgress
from .scrollable import ScrollablePanel
from .selection_widgets import configure_mode_selector
from .materials_workspace import MaterialsWorkspace
from .growth_workspace import GrowthWorkspace
from .backend import SessionBackend, StatusMailbox
from .rotation_widgets import RotationIndicator
from .generator_controls import (cooling_review_action, cooling_trip_message,
                                 generator_interlock_message, percent_target)
from .recording_view import RecordingHistory
from .growth_display import GrowthDashboard
from .theme import (
    BG, PANEL, PANEL_2, BORDER, FIELD_BORDER, TEXT, MUTED, TEAL, BLUE, GREEN, AMBER, RED,
    configure_form_styles, configure_button_styles, text_options, tint,
)
from .typography import (
    BODY_FONT, BUTTON_FONT, COMPACT_METRIC_FONT, ENTRY_FONT, HEADING_FONT,
    LEGEND_FONT, METRIC_FONT, MONO_FONT, SECTION_FONT, SMALL_BOLD_FONT,
    SMALL_FONT, TITLE_FONT,
)


TRANSLATION_RECOVERY_SPEED_MM_PER_MIN = Decimal("10")


@dataclass(frozen=True, slots=True)
class ConnectionSettings:
    generator_port: str = ""
    balance_port: str = ""
    rotation_port: str = ""
    translation_host: str = "192.168.33.1"
    translation_port: int = 503
    minimum_position: Decimal = TRANSLATION_MINIMUM_MM
    maximum_position: Decimal = TRANSLATION_MAXIMUM_MM
    maximum_power: Decimal = Decimal("5")
    maximum_voltage: Decimal = Decimal("5")
    load_warning_percent: Decimal = Decimal("30")
    allow_controls: bool = False


def discovered_connection_settings(
    current: ConnectionSettings,
    result: DiscoveredDevices,
    *,
    keep_translation: bool = False,
) -> ConnectionSettings:
    """Replace stale addresses; never choose an ambiguous or unverified match."""
    if result.cancelled:
        return current
    busy = {port.casefold() for port in result.serial.reserved}
    changes: dict[str, object] = {}
    for role in ("generator", "balance", "rotation"):
        key = f"{role}_port"
        previous = getattr(current, key)
        changes[key] = (
            previous if previous.casefold() in busy or result.serial.inventory_error
            else getattr(result.serial, role)
        )
    if not keep_translation:
        endpoint = result.translations[0] if len(result.translations) == 1 else None
        changes["translation_host"] = endpoint.host if endpoint is not None else ""
        if endpoint is not None:
            changes["translation_port"] = endpoint.port
    return replace(current, **changes)


SessionBuilder = Callable[
    [bool, ConnectionSettings, Queue[DeviceEvent]],
    tuple[dict[str, DeviceWorker[object]], set[str]],
]


def translation_recovery_target(
    position: Decimal,
    minimum: Decimal,
    maximum: Decimal,
) -> tuple[Decimal, str] | None:
    """Return the nearest safe boundary and engineering direction, if needed."""
    if position < minimum:
        return minimum, "up"
    if position > maximum:
        return maximum, "down"
    return None


class AxisRangeTracker:
    """Auto-range an axis: expand immediately and contract without jitter."""

    def __init__(self, minimum_span: float, *, nonnegative: bool = False) -> None:
        self.minimum_span = minimum_span
        self.nonnegative = nonnegative
        self.current: tuple[float, float] | None = None

    def update(self, values: list[float]) -> tuple[float, float]:
        if not values:
            return self.current or (0.0, self.minimum_span)
        low, high = min(values), max(values)
        span = max(high - low, self.minimum_span)
        padding = max(span * 0.12, self.minimum_span * 0.08)
        center = (low + high) / 2
        desired_low = center - span / 2 - padding
        desired_high = center + span / 2 + padding
        if self.nonnegative and low >= 0:
            desired_low = max(0.0, desired_low)
            desired_high = max(desired_high, desired_low + self.minimum_span)
        if self.current is None:
            self.current = desired_low, desired_high
        else:
            old_low, old_high = self.current
            # Important changes are shown immediately; quiet data slowly gains detail.
            new_low = desired_low if desired_low < old_low else old_low + 0.08 * (desired_low - old_low)
            new_high = desired_high if desired_high > old_high else old_high + 0.08 * (desired_high - old_high)
            self.current = new_low, new_high
        return self.current

    def clear(self) -> None:
        self.current = None


class RoundedBadge(tk.Canvas):
    """Fixed-size status pill that cannot make its parent layout jump.

    A pale tint with coloured text and outline: it reports a state. Solid
    fills are reserved for buttons, so the pill does not look pressable.
    """

    def __init__(
        self,
        master: tk.Misc,
        *,
        width: int = 164,
        height: int = 30,
        background: str = PANEL_2,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=height,
            background=background,
            highlightthickness=0,
            bd=0,
        )
        self._badge_width = width
        self._badge_height = height

    def set(self, text: str, color: str) -> None:
        self.delete("all")
        width = self._badge_width
        height = self._badge_height
        fill = tint(color)
        # End arcs, a body and two edge lines form a stable outlined pill.
        self.create_oval(1, 1, height - 1, height - 1, fill=fill, outline=color)
        self.create_oval(width - height + 1, 1, width - 1, height - 1, fill=fill, outline=color)
        self.create_rectangle(height / 2, 1, width - height / 2, height - 1, fill=fill, outline="")
        for y in (1, height - 1):
            self.create_line(height / 2, y, width - height / 2, y, fill=color)
        self.create_text(
            width / 2,
            height / 2,
            text=text,
            fill=color,
            font=SMALL_BOLD_FONT,
        )


class DualAxisTrendChart(tk.Canvas):
    """Combined generator/balance trend with independently scaled Y axes."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        title: str,
        left_unit: str,
        right_unit: str,
        height: int = 215,
    ) -> None:
        super().__init__(
            master,
            height=height,
            background=PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
            bd=0,
        )
        self.title = title
        self.left_unit = left_unit
        self.right_unit = right_unit
        self.power_labels = ("Actual power", "Working power")
        self.left_series: tuple[tuple[tuple[float, float], ...], ...] = ()
        self.right_series: tuple[tuple[tuple[float, float], ...], ...] = ()
        self.left_range = AxisRangeTracker(1.0, nonnegative=True)
        self.right_range = AxisRangeTracker(1.0)
        self.bind("<Configure>", lambda _event: self.redraw())

    def set_series(
        self,
        left: Iterable[tuple[tuple[float, float], ...]],
        right: Iterable[tuple[tuple[float, float], ...]],
    ) -> None:
        self.left_series = tuple(left)
        self.right_series = tuple(right)
        self.redraw()

    def clear(self) -> None:
        self.left_series = ()
        self.right_series = ()
        self.left_range.clear()
        self.right_range.clear()
        self.redraw()

    def _draw_header(self, width: int) -> int:
        """Put the title above a measured, wrapping legend, never beside it."""
        margin = 18
        title = self.create_text(
            margin, 14, text=self.title, anchor="nw", fill=TEXT,
            font=SECTION_FONT, width=max(1, width - margin * 2), tags="chart-title",
        )
        title_box = self.bbox(title)
        row_y = (title_box[3] if title_box else 40) + 10
        legend: list[tuple[str, str]] = []
        actual_label,working_label=getattr(self,"power_labels",("Actual power","Working power"))
        if self.left_series and self.left_series[0]:
            legend.append((f"━ {actual_label} {self.left_series[0][-1][1]:.3f}%", TEAL))
        if len(self.left_series) > 1 and self.left_series[1]:
            legend.append((f"┄ {working_label} {self.left_series[1][-1][1]:.3f}%", BLUE))
        if self.right_series and self.right_series[0]:
            legend.append((f"● Weight {self.right_series[0][-1][1]:.3f}", AMBER))
        cursor, row_height = margin, 0
        for label, color in legend:
            item = self.create_text(
                cursor, row_y, text=label, anchor="nw", fill=color,
                font=LEGEND_FONT, tags="chart-legend",
            )
            box = self.bbox(item)
            if box is None:
                continue
            if box[2] > width - margin and cursor > margin:
                row_y += row_height + 8
                cursor, row_height = margin, 0
                self.coords(item, cursor, row_y)
                box = self.bbox(item)
            if box[2] > width - margin:
                self.itemconfigure(item, width=max(1, width - margin * 2))
                box = self.bbox(item)
            row_height = max(row_height, box[3] - box[1])
            cursor = box[2] + 20
        return row_y + row_height + 22

    def redraw(self) -> None:
        self.delete("all")
        width = self.winfo_width()
        height = self.winfo_height()
        if width <= 1 or height <= 1:
            return  # Wait for the first real layout instead of drawing beyond its bounds.
        top, bottom = self._draw_header(width), height - 46
        all_series = self.left_series + self.right_series
        all_points = [point for series in all_series for point in series]
        if not all_points:
            self.create_text(width / 2, height / 2, text="Waiting for readings…",
                             fill=MUTED, font=BODY_FONT)
            return
        xs = [point[0] for point in all_points]
        x_min, x_max = min(xs), max(xs)
        if x_max <= x_min:
            x_max = x_min + 1
        left_values = [point[1] for series in self.left_series for point in series]
        right_values = [point[1] for series in self.right_series for point in series]
        left_min, left_max = self.left_range.update(left_values)
        right_min, right_max = self.right_range.update(right_values)

        ticks = []
        left_tick_width = right_tick_width = 0
        for index in range(5):
            left_value = left_max - (left_max - left_min) * index / 4
            right_value = right_max - (right_max - right_min) * index / 4
            left_item = self.create_text(0, 0, text=f"{left_value:.3g}", anchor="e",
                                         fill=MUTED, font=MONO_FONT, tags="chart-tick")
            right_item = self.create_text(0, 0, text=f"{right_value:.4g}", anchor="w",
                                          fill=AMBER, font=MONO_FONT, tags="chart-tick")
            for item, side in ((left_item, "left"), (right_item, "right")):
                box = self.bbox(item)
                if box:
                    if side == "left":
                        left_tick_width = max(left_tick_width, box[2] - box[0])
                    else:
                        right_tick_width = max(right_tick_width, box[2] - box[0])
            ticks.append((left_item, right_item))
        # Measured tick widths keep large values clear of the vertical titles.
        left = max(90, left_tick_width + 46)
        right = width - max(90, right_tick_width + 46)
        if right - left < 60 or bottom - top < 60:
            for items in ticks:
                for item in items:
                    self.delete(item)
            self.create_text(
                width / 2, top + 12, text="Enlarge the window to view the plot",
                fill=MUTED, font=BODY_FONT, width=max(1, width - 32), anchor="n",
            )
            return
        for index, (left_item, right_item) in enumerate(ticks):
            y = top + (bottom - top) * index / 4
            self.create_line(left, y, right, y, fill=BORDER, width=1)
            self.coords(left_item, left - 10, y)
            self.coords(right_item, right + 10, y)
        axis_center = (top + bottom) / 2
        self.create_text(
            17,
            axis_center,
            text=self.left_unit,
            angle=90,
            fill=BLUE,
            font=SMALL_FONT,
        )
        self.create_text(
            width - 17,
            axis_center,
            text=self.right_unit,
            angle=270,
            fill=AMBER,
            font=SMALL_FONT,
        )
        span = max(1, round(x_max - x_min))
        self.create_text(right, bottom + 18, text=f"last {span} s", anchor="ne",
                         fill=MUTED, font=SMALL_FONT)

        def map_point(
            point: tuple[float, float], axis_min: float, axis_max: float
        ) -> tuple[float, float]:
            x, y = point
            px = left + (x - x_min) / (x_max - x_min) * (right - left)
            py = bottom - (y - axis_min) / (axis_max - axis_min) * (bottom - top)
            return px, py

        for index, series in enumerate(self.left_series):
            if not series:
                continue
            coords = [coordinate for point in series for coordinate in map_point(point, left_min, left_max)]
            color = (TEAL, BLUE)[index % 2]
            if len(series) == 1:
                x, y = map_point(series[0], left_min, left_max)
                self.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")
            else:
                self.create_line(*coords, fill=color, width=2, dash=(7, 4) if index % 2 else (), smooth=True)
        for series in self.right_series:
            if not series:
                continue
            coords = [coordinate for point in series for coordinate in map_point(point, right_min, right_max)]
            if len(series) == 1:
                x, y = map_point(series[0], right_min, right_max)
                self.create_oval(x - 2, y - 2, x + 2, y + 2, fill=AMBER, outline="")
            else:
                self.create_line(*coords, fill=AMBER, width=2, smooth=True)

class ControlDashboard(tk.Tk):
    """First integrated GUI; widgets never access instruments directly."""

    def __init__(
        self,
        workers: dict[str, DeviceWorker[object]],
        events: Queue[DeviceEvent],
        *,
        simulation: bool,
        controls_enabled: bool,
        writable_devices: set[str] | None = None,
        maximum_power_percent: Decimal,
        session_builder: SessionBuilder | None = None,
        connection_settings: ConnectionSettings | None = None,
        device_discovery: Callable[..., DiscoveredDevices] = discover_devices,
        initial_physical: bool = False,
        event_factory: Callable | None = None,
    ) -> None:
        from .app_icon import configure_windows_identity, install_window_icon
        configure_windows_identity()
        super().__init__()
        install_window_icon(self)
        self.workers = workers
        self.events = events
        self.simulation = simulation
        self.controls_enabled = controls_enabled
        self.writable_devices = (
            set(workers) if simulation else set(writable_devices or ())
        )
        self.maximum_power_percent = maximum_power_percent
        self.session_builder = session_builder
        self.event_factory = event_factory
        self.connection_settings = connection_settings or ConnectionSettings(
            maximum_power=maximum_power_percent
        )
        # Discovery edits the next connection, not the endpoints owned by
        # existing workers. Keep those reservations stable across rescans.
        self._session_connection_settings = self.connection_settings
        self._physical_translation_limits = (
            self.connection_settings.minimum_position, self.connection_settings.maximum_position,
        )
        self.device_discovery = device_discovery
        self._connection_cache_enabled = True
        self._saved_connection_addresses: dict = {}
        self._address_cache_warning = ""
        self._discovery_active = False
        self._discovery_cancel = Event()
        self._session_connect_cancel = Event()
        # Keep scan messages independent of device/session queues.
        self._discovery_events = StatusMailbox()
        self._discovery_report = "Use Detect devices to refresh serial ports and Ethernet addresses."
        self._connection_dialog: tk.Toplevel | None = None
        self._connection_fields: dict[str, ttk.Entry] = {}
        self._connection_actions: list[tk.Widget] = []
        self._connection_scan_button: ttk.Button | None = None
        self._connection_scan_status: tk.StringVar | None = None
        self._connection_scan_report: tk.Text | None = None
        self._last_discovery_result: DiscoveredDevices | None = None
        self._discovery_translation_target = (
            self.connection_settings.translation_host or DEFAULT_TRANSLATION_HOST,
            self.connection_settings.translation_port,
        )
        self._translation_help_needed = False
        self._translation_help_banner: ttk.Frame | None = None
        self._gated_buttons: dict[str, list[ttk.Button]] = {}
        self.translation_mode_buttons: list[ttk.Radiobutton] = []
        self._switching_session = False
        self._translation_interlock = "translation" in workers
        self._translation_recovery_prompted = False
        self._translation_recovery_moving = False
        self.started_at = events.started_monotonic if isinstance(events,SessionBackend) else time.monotonic()
        self._plot_pending=False
        self._recording_dialog=None
        self._trial_dialog=None
        self._growth_locked=False
        self._growth_view_live=False
        self._growth_last_paint=0.
        self._closing = False
        self._latest: dict[str, object] = {}
        self._generator_enable_ready = False
        self._display_failed = set()
        self._status_vars: dict[str, tk.StringVar] = {}
        self._status_lamps: dict[str, tk.Canvas] = {}
        self._jog_active = False
        self._jog_direction = 0
        self._jog_cancel: Event | None = None
        self.translation_speed_value = tk.StringVar(value="100")
        self.translation_target_value = tk.StringVar(value="0")
        self._translation_auto_initialized = False
        self._translation_last_mode = "manual"
        self.step_speed_value = tk.StringVar(value="1")
        self.step_speed_value.trace_add("write", self._update_translation_speed_indicator)
        self._step_dialog: StepSetupDialog | None = None
        self._step_setup_id = 0
        self._step_running = False
        self._step_start_pending = False
        self._step_permit: StepPermit | None = None
        self._translation_feedback_after = None
        self._last_step_phase = "idle"
        self.translation_speed_badge: RoundedBadge | None = None
        self.translation_speed_value.trace_add(
            "write", self._update_translation_speed_indicator
        )
        self._calibration_dialog: tk.Toplevel | None = None
        self._calibration_position = tk.StringVar(value="— mm")
        self._calibration_jog_active = False
        self._calibration_jog_direction = 0
        self._calibration_jog_cancel: Event | None = None
        self._calibration_motion_buttons: dict[int, ttk.Button] = {}
        self._calibration_waiting_for_stop = False
        self._calibration_waiting_for_position = False
        self._limit_dialog: LimitSetupDialog | None = None
        self._limit_cancel = Event()
        self._hardware_limit_status: LimitStatus | None = None
        self._last_limit_message = ""
        self._power_actual = TimeSeries(900)
        self._power_setpoint = TimeSeries(900)
        self._weight = TimeSeries(900)
        self._workspace_mode = "setup"
        self._setup_workspace_widgets: list[tk.Misc] = []

        self.title("CZ Control · Growth Station")
        available_width = max(900, self.winfo_screenwidth() - 80)
        available_height = max(620, self.winfo_screenheight() - 100)
        self.geometry(f"{min(1480, available_width)}x{min(960, available_height)}")
        self.minsize(min(1240, available_width), min(780, available_height))
        self.configure(background=BG)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if sys.platform=="darwin":self.createcommand("tk::mac::Quit",self._on_close)
        self._configure_style()
        self._build_menu()
        self._build_window()
        if initial_physical:
            self.after(50, lambda: self._switch_session(False, self.connection_settings, confirm_controls=False))
        else:
            self.after(50, self._start_workers)
        self.after(100, self._drain_events)
        self.after(250, self._update_clock)
        if self.simulation and getattr(self, "_auto_discover", True):
            self.after(350, lambda: self._begin_device_discovery(
                self.connection_settings.translation_host,
                self.connection_settings.translation_port,
                prefer_saved=True,
            ))

    def _configure_style(self) -> None:
        # A global *Font overrides ttk label styles, flattening every heading
        # and numeric readout into body text. Keep widget defaults scoped.
        self.option_add("*Menu.font", BODY_FONT)
        self.option_add("*Listbox.font", BODY_FONT)
        self.option_add("*Text.font", BODY_FONT)
        self.option_add("*TEntry.font", ENTRY_FONT)
        self.option_add("*TCombobox.font", ENTRY_FONT)
        style = ttk.Style(self)
        style.theme_use("clam")
        configure_form_styles(style)
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", TEAL)
        self.option_add("*TCombobox*Listbox.selectForeground", PANEL)
        self.option_add("*TCombobox*Listbox.font", BODY_FONT)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Card.TFrame", background=PANEL_2)
        style.configure("TLabel", background=BG, foreground=TEXT,
                        font=BODY_FONT)
        style.configure("Panel.TLabel", background=PANEL, foreground=TEXT)
        style.configure("Card.TLabel", background=PANEL_2, foreground=TEXT)
        style.configure("Muted.TLabel", background=PANEL_2, foreground=MUTED, font=SMALL_FONT)
        style.configure("Title.TLabel", background=BG, foreground=TEXT,
                        font=TITLE_FONT)
        style.configure("Section.TLabel", background=PANEL_2, foreground=TEXT,
                        font=SECTION_FONT)
        style.configure("Metric.TLabel", background=PANEL_2, foreground=TEXT,
                        font=METRIC_FONT)
        style.configure("TRadiobutton", font=BODY_FONT, padding=(4, 3))
        self._mode_selector_images = configure_mode_selector(style, self)
        style.configure("TCheckbutton", font=BODY_FONT, padding=(4, 3))
        self._button_images = configure_button_styles(style, self)
        style.configure("TEntry", fieldbackground="#ffffff", foreground=TEXT,
                        insertcolor=TEXT, bordercolor=FIELD_BORDER, lightcolor=PANEL,
                        padding=8, font=ENTRY_FONT)
        style.configure(
            "Locked.TEntry",
            fieldbackground="#e7ebee",
            foreground=MUTED,
            bordercolor=BORDER,
            padding=8, font=ENTRY_FONT,
        )
        style.map(
            "Locked.TEntry",
            fieldbackground=[("readonly", "#e7ebee")],
            foreground=[("readonly", MUTED)],
        )

    def _build_menu(self) -> None:
        menu = tk.Menu(self)
        tools = tk.Menu(menu, tearoff=False)
        tools.add_command(label="Review cooling fault 51950…", command=self._review_cooling_fault)
        tools.add_separator()
        tools.add_command(label="Translation safety setup…", command=self._open_limit_setup)
        tools.add_command(
            label="Translation calibration…",
            command=self._open_translation_calibration,
        )
        menu.add_cascade(label="Tools", menu=tools)
        # Under RS232 remote control the generator panel cannot reset a fault.
        errors = tk.Menu(menu, tearoff=False)
        errors.add_command(label="Reset generator fault…", command=self._reset_generator_fault)
        menu.add_cascade(label="Error treatment", menu=errors)
        self.configure(menu=menu)

    def _open_limit_setup(self) -> None:
        if getattr(self,"_growth_locked",False):return
        if self.simulation:
            messagebox.showinfo("Translation safety setup", "Connect a physical translation controller first. "
                                "Demo mode cannot commission hardware.", parent=self)
            return
        if self._switching_session or "translation" not in self.workers:
            messagebox.showinfo("Translation safety setup", "Connect the translation controller first.", parent=self)
            return
        if self._step_running or self._calibration_dialog is not None:
            messagebox.showinfo("Translation safety setup", "Stop Step insertion and close calibration before setup.", parent=self)
            return
        if self._limit_dialog is not None:
            self._limit_dialog.lift()
            return
        self._end_translation_jog()
        self._close_step_setup()
        self._limit_cancel = Event()
        self._limit_dialog = LimitSetupDialog(
            self, writable="translation" in self.writable_devices,
            on_action=self._limit_action, on_close=self._close_limit_setup,
        )
        self._refresh_control_gates()
        self._limit_action("refresh_limits", (), {})

    def _limit_action(self, name, args, kwargs) -> None:
        dialog = self._limit_dialog
        if dialog is None:
            return
        dialog.set_busy(True)
        cancel = self._limit_cancel
        approved_at = time.monotonic()
        if name in {"configure_limits", "restore_agreed_setup"}:
            status = self._hardware_limit_status
            if status is None or status.configuration is None:
                dialog.set_error("Read and review the motor identity before applying settings")
                return
            config = status.configuration
            kwargs = {**kwargs, "expected_identity": (config.part, config.serial, config.firmware)}

        def action(runtime):
            if name != "cancel_limit_test" and (cancel.is_set() or time.monotonic() - approved_at > 5):
                raise ValueError("Safety action was cancelled or its confirmation expired")
            return runtime.safety_action(name, *args, **kwargs)

        if not self._submit("translation", f"hardware safety: {name}", action):
            dialog.set_error("Translation worker is unavailable")

    def _close_limit_setup(self) -> None:
        self._limit_cancel.set()
        if self._limit_dialog is not None:
            self._submit("translation", "cancel safety test on dialog close",
                         lambda runtime: runtime.safety_action("cancel_limit_test"))
            self._limit_dialog.destroy()
            self._limit_dialog = None
        self._refresh_control_gates()

    def _show_limit_status(self, status: LimitStatus) -> None:
        previous = self._hardware_limit_status
        new_trip = status.trip_sequence != getattr(previous, "trip_sequence", 0)
        self._hardware_limit_status = status
        if self._limit_dialog is not None:
            self._limit_dialog.update_status(status)
        if status.upper or status.lower:
            self._set_status("translation", "BOTH LIMITS" if status.upper and status.lower else
                             "UPPER LIMIT" if status.upper else "LOWER LIMIT", RED if status.latched else AMBER)
        elif status.ready:
            self._set_status("translation", "LIVE", GREEN)
        if not status.ready:
            self._set_status("translation", "LIMIT FAULT" if status.latched else "SAFETY SETUP", RED if status.latched else AMBER)
        if (not status.ready or new_trip) and self._step_permit is not None:
            self._step_permit.cancelled.set()
        blocked_direction = 1 if status.last_limit == "upper" else -1 if status.last_limit == "lower" else 0
        direction = getattr(self, "_jog_direction", 0)
        if self._jog_active and (not status.allows(direction) or new_trip and direction == blocked_direction):
            self._end_translation_jog()
        direction = getattr(self, "_calibration_jog_direction", 0)
        if getattr(self, "_calibration_jog_active", False) and (
                not status.allows(direction) or new_trip and direction == blocked_direction):
            self._stop_calibration_jog()
        message = (status.reason, status.test, status.stationary_tests, status.stopping_tests, status.ready, status.trip_sequence)
        if message != self._last_limit_message:
            self._last_limit_message = message
            self._log(f"Translation safety: {status.reason}" + (f" · {status.test}" if status.test else ""),
                      error=status.latched)
        self._refresh_control_gates()

    def _build_window(self) -> None:
        root = ttk.Frame(self, padding=(22, 18, 22, 18))
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=3, minsize=360)
        root.columnconfigure(1, weight=2, minsize=480)
        root.rowconfigure(2, weight=1)

        self._build_header(root)
        self._build_workspace_selector(root)

        plots = ttk.Frame(root)
        plots.grid(row=2, column=0, sticky="nsew", padx=(0, 12))
        plots.columnconfigure(0, weight=1)
        plots.rowconfigure(0, weight=1)
        self.process_chart = DualAxisTrendChart(
            plots,
            title="Process trend",
            left_unit="generator power (%)",
            right_unit="balance weight",
        )
        self.process_chart.grid(row=0, column=0, sticky="nsew")

        controls_panel = ScrollablePanel(root, width=920, height=640, background=BG)
        controls_panel.grid(row=2, column=1, sticky="nsew")
        controls = controls_panel.content
        controls.columnconfigure(0, weight=1)
        controls.columnconfigure(1, weight=1)
        for row in range(2):
            controls.rowconfigure(row, weight=1)
        self._build_generator_card(controls, 0, 0)
        self._build_balance_card(controls, 0, 1)
        self._build_translation_card(controls, 1, 0)
        self._build_rotation_card(controls, 1, 1)
        self._device_cards = tuple(controls.winfo_children())
        self._device_card_columns = None
        controls_panel.canvas.bind("<Configure>", self._layout_device_cards, add=True)

        log = self._build_log(root)
        self._setup_workspace_widgets = [plots, controls_panel, log]

        self.materials_workspace = MaterialsWorkspace(root)
        self.growth_workspace = GrowthWorkspace(root, materials_result=lambda:self.materials_workspace.calculated_batch,
                                               on_start=self._start_growth_demo,on_trial=self._show_trial)
        self.growth_workspace.set_demo_available(self.simulation)
        self.growth_dashboard=GrowthDashboard(root,on_stop=self._end_growth_demo,on_plan=self._growth_back_to_plan,
                                              simulation=self.simulation,on_trial=self._show_trial)
        self.growth_dashboard.grid(row=2,column=0,columnspan=2,rowspan=2,sticky="nsew")
        self.growth_workspace.grid(
            row=2,
            column=0,
            columnspan=2,
            rowspan=2,
            sticky="nsew",
        )
        self.materials_workspace.grid(row=2, column=0, columnspan=2, rowspan=2, sticky="nsew")
        self._switch_workspace("setup")

    def _layout_device_cards(self, event: tk.Event) -> None:
        required = (
            max(card.winfo_reqwidth() for card in self._device_cards[::2])
            + max(card.winfo_reqwidth() for card in self._device_cards[1::2]) + 16
        )
        columns = 2 if event.width >= required else 1
        if columns == self._device_card_columns:
            return
        self._device_card_columns = columns
        parent = self._device_cards[0].master
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1 if columns == 2 else 0)
        for index, card in enumerate(self._device_cards):
            row, column = divmod(index, columns)
            card.grid(row=row, column=column,
                      padx=(0, 6 if columns == 2 and column == 0 else 0), pady=(0, 10))

    def _build_workspace_selector(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent, style="Panel.TFrame", padding=(8, 6))
        bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ttk.Label(
            bar,
            text="Workspace",
            style="Panel.TLabel",
            font=SMALL_BOLD_FONT,
        ).pack(side="left", padx=(4, 12))
        self.setup_workspace_button = ttk.Button(
            bar,
            text="Manual setup",
            command=lambda: self._switch_workspace("setup"),
        )
        self.setup_workspace_button.pack(side="left", padx=(0, 5))
        self.growth_workspace_button = ttk.Button(
            bar,
            text="Growth control",
            command=lambda: self._switch_workspace("growth"),
        )
        self.growth_workspace_button.pack(side="left", padx=(0, 5))
        self.materials_workspace_button = ttk.Button(
            bar, text="Material prep", command=lambda: self._switch_workspace("materials"),
        )
        self.materials_workspace_button.pack(side="left")

    def _switch_workspace(self, mode: str) -> None:
        """Change visibility only; the session and every active process survive."""
        if mode not in {"setup", "growth", "materials"}:
            raise ValueError(f"Unknown workspace mode: {mode}")
        self._workspace_mode = mode
        if not hasattr(self, "growth_workspace"):
            return
        for widget in self._setup_workspace_widgets:
            widget.grid() if mode == "setup" else widget.grid_remove()
        live=getattr(self,"_growth_view_live",False)
        self.growth_workspace.grid() if mode == "growth" and not live else self.growth_workspace.grid_remove()
        if hasattr(self,"growth_dashboard"):
            self.growth_dashboard.grid() if mode=="growth" and live else self.growth_dashboard.grid_remove()
            if mode=="growth" and live:self.growth_dashboard.refresh()
        self.materials_workspace.grid() if mode == "materials" else self.materials_workspace.grid_remove()
        self.setup_workspace_button.configure(
            style="WorkspaceActive.TButton" if mode == "setup" else "Workspace.TButton"
        )
        self.growth_workspace_button.configure(
            style="WorkspaceActive.TButton" if mode == "growth" else "Workspace.TButton"
        )
        self.materials_workspace_button.configure(
            style="WorkspaceActive.TButton" if mode == "materials" else "Workspace.TButton"
        )
        if mode=="setup" and isinstance(getattr(self,"events",None),SessionBackend):
            # Only repaint the two canvases skipped while hidden. Never replay
            # command acknowledgements, motion state, alarms or control gates.
            for device in ("balance", "translation"):
                event = self.events.device_state(device)
                if event is None or event.kind != "reading" or getattr(self, "_latest", {}).get(device) is not event.payload:
                    continue
                sample = event.payload
                if isinstance(sample, BalanceSnapshot):
                    self.balance_dial.set_reading(sample.value, sample.unit, sample.stable)
                elif isinstance(sample, TranslationSnapshot):
                    self.translation_ruler.set_reading(sample.position_mm, self.connection_settings.minimum_position,
                                                       self.connection_settings.maximum_position)
            self._redraw_process_chart()

    def _build_header(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        header.columnconfigure(1, weight=1)
        ttk.Label(header, text="Growth Station", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.mode_badge = tk.Label(header, text="", bg=GREEN, fg="#ffffff",
                                   font=SMALL_BOLD_FONT, padx=10, pady=6)
        self.mode_badge.grid(
            row=0, column=1, padx=18, sticky="w"
        )
        self._refresh_mode_badge()
        self.connection_button = ttk.Button(
            header, text="Connection setup", command=self._open_connection_setup
        )
        self.connection_button.grid(row=0, column=2, padx=(0, 16), sticky="e")
        self.recording_var=tk.StringVar(value="Recording…")
        self.recording_button=ttk.Button(header,textvariable=self.recording_var,width=18,command=self._show_recording)
        self.recording_button.grid(row=0,column=3,padx=(0,12))
        self.clock_var = tk.StringVar(value="")
        ttk.Label(header, textvariable=self.clock_var).grid(row=0, column=4, sticky="e")
        self.recording_warning=tk.StringVar()
        self.recording_warning_label=ttk.Label(header,textvariable=self.recording_warning,foreground=RED,font=SMALL_BOLD_FONT,wraplength=1100)
        self.recording_warning_label.grid(row=1,column=0,columnspan=5,sticky="ew")
        self.recording_warning_label.grid_remove()
        self.growth_lock_var=tk.StringVar()
        self.growth_lock_label=ttk.Label(header,textvariable=self.growth_lock_var,foreground=TEAL,font=SMALL_BOLD_FONT,wraplength=1100)
        self.growth_lock_label.grid(row=2,column=0,columnspan=5,sticky="ew")
        self.growth_lock_label.grid_remove()

    def _start_growth_demo(self,plan,scenario,trial_name):
        if not self.simulation or not isinstance(self.events,SessionBackend):return
        if (self._switching_session or self._discovery_active or self._step_running or self._step_start_pending or self._jog_active
                or self._calibration_dialog is not None or self._limit_dialog is not None):
            messagebox.showinfo("Finish manual setup","Stop motion / Step insertion and close setup dialogs before starting the demo.",parent=self)
            return
        generator=self.events.latest("generator");balance=self.events.latest("balance");translation=self.events.latest("translation")
        if generator and generator.payload.ramp_active:
            messagebox.showinfo("Generator ramp active","Hold the manual ramp before starting the demo.",parent=self);return
        if translation and translation.payload.velocity_mm_per_min!=0:
            messagebox.showinfo("Translation moving","Stop manual motion before starting the demo.",parent=self);return
        baseline=self.events.history("weight_g")
        minimum=float(self.connection_settings.minimum_position);maximum=float(self.connection_settings.maximum_position)
        length=sum(stage.length_mm for stage in plan.stages)
        if length>maximum-minimum-10:
            messagebox.showerror("Demo travel range","This demo profile is longer than the configured travel range.",parent=self);return
        position=float(translation.payload.position_mm) if translation else 0.
        position=max(minimum+5,min(position,maximum-length-5))
        run=self.events.start_growth_demo(plan,baseline_g=baseline[-1][1] if baseline else 0.,
            position_mm=position,scenario=scenario,trial_name=trial_name)
        self._growth_locked=True;self._growth_view_live=True
        self._close_step_setup()
        self.growth_dashboard.set_run(run)
        self.growth_lock_var.set("DEMO GROWTH · Manual setup is read-only. Monitoring continues; End demo restores editing.")
        self.growth_lock_label.grid()
        self._refresh_control_gates();self.connection_button.state(["disabled"])
        self._switch_workspace("growth")
        self._log(f"Growth GUI demo ‘{run.trial_name}’ started: {plan.target_mass_g:.3f} g · {scenario}; no controller commands.")

    def _end_growth_demo(self,*,confirm=True):
        if not getattr(self,"_growth_locked",False):return
        if confirm and not messagebox.askyesno("End demo growth?","End playback and restore manual editing? No physical process is running.",parent=self):return
        if isinstance(self.events,SessionBackend):self.events.end_growth_demo()
        self._growth_locked=False;self.growth_lock_var.set("")
        self.growth_lock_label.grid_remove()
        for name in ("power_target","power_slope","rotation_target","translation_target","translation_speed"):
            widget=getattr(self,name,None)
            if widget is not None:widget.state(["!disabled"])
        self._apply_translation_mode()
        self._refresh_control_gates();self.connection_button.state(["!disabled"])
        self.growth_dashboard.refresh()
        self._log("Growth GUI demo ended; manual editing restored.")

    def _growth_back_to_plan(self):
        if not self.simulation:return
        run=self.growth_dashboard.run
        if run is not None and run.active:return
        self._end_growth_demo(confirm=False)
        self._growth_view_live=False;self._switch_workspace("growth")

    def _card(
        self, parent: ttk.Frame, row: int, column: int, title: str, device: str
    ) -> ttk.Frame:
        short = getattr(self, "_short_setup", False)
        frame = ttk.Frame(parent, style="Card.TFrame", padding=(14, 5 if short else 11))
        frame.grid(
            row=row,
            column=column,
            sticky="nsew",
            padx=(0 if column == 0 else 4, 4 if column == 0 else 0),
            pady=(0 if row == 0 else 4, 4 if row == 0 else 0),
        )
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        header = ttk.Frame(frame, style="Card.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4 if short else 8))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text=title, style="Section.TLabel").grid(row=0, column=0, sticky="w")
        lamp = tk.Canvas(header, width=12, height=12, bg=PANEL_2,
                         highlightthickness=0, bd=0)
        lamp.create_oval(
            2, 2, 10, 10,
            fill=AMBER if device in self.workers else MUTED,
            outline="",
            tags="lamp",
        )
        lamp.grid(row=0, column=1, padx=(8, 4))
        state = "STARTING" if device in self.workers else "NOT CONFIGURED"
        variable = tk.StringVar(value=state)
        # The state word starts at its lamp, so the two read as one status.
        # The slot stays 15 characters wide: changing states never move it.
        ttk.Label(header, textvariable=variable, style="Muted.TLabel",
                  width=15, anchor="w", font=SMALL_BOLD_FONT).grid(row=0, column=2, sticky="e")
        self._status_lamps[device] = lamp
        self._status_vars[device] = variable
        return frame

    def _build_generator_card(self, parent: ttk.Frame, row: int, column: int) -> None:
        card = self._card(parent, row, column, "Generator · UDC power control", "generator")
        self.generator_target_metric = tk.StringVar(value="— %")
        self.generator_setpoint_metric = tk.StringVar(value="— %")
        self.generator_actual_metric = tk.StringVar(value="— %")
        self.generator_detail = tk.StringVar(value="Waiting for generator\n")
        metrics = ttk.Frame(card, style="Card.TFrame")
        metrics.grid(row=1, column=0, columnspan=2, sticky="ew")
        for metric_column in range(3):
            metrics.columnconfigure(metric_column, weight=1, uniform="generator-metric")
        metric_definitions = (
            ("Working power", self.generator_setpoint_metric, TEXT),
            ("Actual power", self.generator_actual_metric, TEAL),
            ("Target", self.generator_target_metric, BLUE),
        )
        for metric_column, (label, variable, color) in enumerate(metric_definitions):
            ttk.Label(metrics, text=label, style="Muted.TLabel").grid(
                row=0,
                column=metric_column,
                sticky="w",
                padx=(0 if metric_column == 0 else 4, 4 if metric_column < 2 else 0),
            )
            ttk.Label(
                metrics,
                textvariable=variable,
                style="Card.TLabel",
                font=COMPACT_METRIC_FONT,
                foreground=color,
            ).grid(
                row=1,
                column=metric_column,
                sticky="w",
                padx=(0 if metric_column == 0 else 4, 4 if metric_column < 2 else 0),
            )
        detail = ttk.Label(card, textvariable=self.generator_detail, style="Muted.TLabel",
                           font=SMALL_FONT, wraplength=420)
        detail.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(5, 0))
        inputs = ttk.Frame(card, style="Card.TFrame")
        spacing = 5 if getattr(self, "_short_setup", False) else 8
        inputs.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(spacing, 0))
        inputs.columnconfigure(0, weight=1)
        inputs.columnconfigure(1, weight=1)
        ttk.Label(inputs, text="Target power (%)", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.power_target_value = tk.StringVar(value="0")
        self.power_target = ttk.Entry(inputs, width=9, textvariable=self.power_target_value)
        self.power_target.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        ttk.Label(inputs, text="Slope %/h", style="Muted.TLabel").grid(row=0, column=1, sticky="w")
        self.power_slope = ttk.Entry(inputs, width=9)
        self.power_slope.insert(0, "1.0")
        self.power_slope.grid(row=1, column=1, sticky="ew", padx=(4, 0))
        buttons = ttk.Frame(card, style="Card.TFrame")
        buttons.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(spacing, 0))
        buttons.columnconfigure(0, weight=1)
        buttons.columnconfigure(1, weight=1)
        self.ramp_button = ttk.Button(buttons, text="Start ramp", style="Accent.TButton",
                                      command=self._start_ramp)
        self.ramp_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.hold_button = ttk.Button(buttons, text="Hold", command=self._hold_ramp)
        self.hold_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.output_on_button = ttk.Button(buttons, text="Enable output…", command=self._enable_generator_output)
        self.output_on_button.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(6, 0))
        self.output_off_button = ttk.Button(buttons, text="Output OFF", style="Danger.TButton",
                                            command=self._disable_generator_output)
        self.output_off_button.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(6, 0))
        self.generator_safety_note = tk.StringVar(value="Enable at zero, then ramp. Hold fixes power; UDC feedback continues.")
        note = ttk.Label(card, textvariable=self.generator_safety_note, style="Muted.TLabel",
                         font=SMALL_FONT, wraplength=330)
        note.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(5, 0))
        if sys.platform == "win32":
            # Use the available card width for live readings and fault text.
            # A fixed 330 px wrap can push the motion controls off the bottom.
            def fit_message(event):
                length = max(1, event.width - 4)
                if int(event.widget.cget("wraplength")) != length:
                    event.widget.configure(wraplength=length)

            for label in (detail, note):
                label.configure(width=1, wraplength=460)
                label.bind("<Configure>", fit_message, add=True)
        self.load_reference_button = ttk.Button(buttons, text="Relearn normal load…", command=self._reset_load_reference)
        self.load_reference_button.grid(row=2,column=0,columnspan=2,sticky="ew",pady=(5,0))
        self._gate(self.load_reference_button,"generator")
        self._gate(self.ramp_button, "generator")
        self._gate(self.hold_button, "generator")
        self._gate(self.output_on_button, "generator")
        self._gate(self.output_off_button, "generator")

    def _build_balance_card(self, parent: ttk.Frame, row: int, column: int) -> None:
        card = self._card(parent, row, column, "Balance", "balance")
        self.balance_metric = tk.StringVar(value="—")
        self.balance_detail = tk.StringVar(value="Waiting for balance")
        ttk.Label(card, textvariable=self.balance_metric, style="Metric.TLabel").grid(
            row=1, column=0, sticky="w"
        )
        ttk.Label(card, textvariable=self.balance_detail, style="Muted.TLabel").grid(
            row=1, column=1, sticky="e"
        )
        card.rowconfigure(2, weight=1)
        self.balance_dial = BalanceDial(card, background=PANEL_2)
        self.balance_dial.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(12, 6))
        self.tare_button = ttk.Button(card, text="Tare balance", command=self._tare)
        self.tare_button.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self._gate(self.tare_button, "balance")

    def _build_translation_card(self, parent: ttk.Frame, row: int, column: int) -> None:
        card = self._card(parent, row, column, "Translation", "translation")
        self.translation_metric = tk.StringVar(value="— mm")
        self.translation_detail = tk.StringVar(value="0 mm/min")
        ttk.Label(card, textvariable=self.translation_metric, style="Metric.TLabel",
                  width=15, anchor="w").grid(
            row=1, column=0, sticky="w"
        )
        ttk.Label(card, textvariable=self.translation_detail, style="Muted.TLabel",
                  width=32, anchor="w").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(3, 0)
        )
        card.rowconfigure(3, weight=1)
        # Children never change the requested size of this container. Both
        # modes use the same widgets, columns and fixed-height mode slot.
        self.translation_controls = ttk.Frame(
            card, style="Card.TFrame", width=464, height=264,
        )
        self.translation_controls.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(10, 0))
        self.translation_controls.grid_propagate(False)
        self.translation_controls.columnconfigure(0, minsize=64)
        self.translation_controls.columnconfigure(1, weight=1)
        self.translation_controls.columnconfigure(2, minsize=156)
        self.translation_controls.rowconfigure(0, weight=1)

        rail = ttk.Frame(self.translation_controls, style="Card.TFrame", width=58)
        rail.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        rail.grid_propagate(False)
        arrows = ttk.Frame(rail, style="Card.TFrame")
        arrows.place(relx=0.5, rely=0.5, anchor="center")
        self.jog_up_button = ttk.Button(arrows, text="▲", width=2, style="Jog.TButton")
        self.jog_down_button = ttk.Button(arrows, text="▼", width=2, style="Jog.TButton")
        self.jog_up_button.grid(row=0, column=0, pady=(0, 7))
        self.jog_down_button.grid(row=1, column=0)
        ttk.Label(arrows, text="Hold", style="Muted.TLabel",
                  font=SMALL_FONT).grid(row=2, column=0, pady=(5, 0))
        for button, direction in ((self.jog_up_button, 1), (self.jog_down_button, -1)):
            button.bind("<ButtonPress-1>",
                        lambda _event, selected=direction: self._begin_translation_jog(selected))
            button.bind("<ButtonRelease-1>", lambda _event: self._end_translation_jog())
            button.bind("<Leave>", lambda _event: self._end_translation_jog())

        form = ttk.Frame(self.translation_controls, style="Card.TFrame")
        form.grid(row=0, column=1, sticky="new", padx=(0, 8))
        form.columnconfigure(0, weight=1)
        selector = ttk.Frame(form, style="Mode.TFrame", padding=3)
        selector.grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.translation_mode = tk.StringVar(value="manual")
        self.translation_mode_buttons = []
        for value, label in (("manual", "Manual"), ("auto", "Auto"), ("step", "Step")):
            button = ttk.Radiobutton(selector, text=label, value=value,
                                     variable=self.translation_mode, command=self._translation_mode_changed,
                                     style="Mode.TRadiobutton", width=0 if sys.platform == "win32" else 6,
                                     takefocus=True)
            button.pack(side="left")
            self.translation_mode_buttons.append(button)
        ttk.Label(form, text="Speed (mm/min)", style="Muted.TLabel").grid(
            row=1, column=0, sticky="w",
        )
        self.translation_speed = ttk.Entry(form, width=9, textvariable=self.translation_speed_value)
        self.translation_speed.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        self.translation_speed_badge = RoundedBadge(form, width=164, height=30, background=PANEL_2)
        self.translation_speed_badge.grid(row=3, column=0, sticky="w", pady=(0, 6))
        self._update_translation_speed_indicator()

        slot = ttk.Frame(form, style="Card.TFrame", width=196, height=116)
        slot.grid(row=4, column=0, sticky="ew")
        slot.grid_propagate(False)
        slot.columnconfigure(0, weight=1, uniform="translation-actions")
        slot.columnconfigure(1, weight=1, uniform="translation-actions")
        slot.rowconfigure(0, minsize=24)
        slot.rowconfigure(1, minsize=42)
        slot.rowconfigure(2, minsize=46)
        self.translation_hint = tk.StringVar(value="Hold an arrow to move.\nRelease to stop.")
        self.translation_manual_hint = ttk.Label(
            slot, textvariable=self.translation_hint, style="Muted.TLabel",
            font=SMALL_FONT,
        )
        self.translation_manual_hint.grid(row=0, column=0, columnspan=2, rowspan=2, sticky="w")
        self.translation_target_label = ttk.Label(slot, text="Target (mm)", style="Muted.TLabel")
        self.translation_target_label.grid(row=0, column=0, columnspan=2, sticky="w")
        self.translation_target = ttk.Entry(slot, width=9, textvariable=self.translation_target_value)
        self.translation_target.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.move_button = ttk.Button(slot, text="Move", width=6, style="Accent.TButton",
                                      command=self._translation_action)
        self.move_button.grid(row=2, column=0, sticky="ew", padx=(0, 3), pady=(6, 0))
        self.translation_stop_button = ttk.Button(slot, text="Stop", width=6, style="Danger.TButton",
                                                  command=self._stop_translation)
        self.translation_stop_button.grid(row=2, column=1, sticky="ew", padx=(3, 0), pady=(6, 0))

        self.translation_ruler = TranslationRuler(self.translation_controls, background=PANEL_2)
        self.translation_ruler.grid(row=0, column=2, sticky="nse")
        self.translation_ruler.set_reading(
            None, self.connection_settings.minimum_position, self.connection_settings.maximum_position,
        )
        for button in (self.jog_up_button, self.jog_down_button, self.move_button, self.translation_stop_button):
            self._gate(button, "translation")
        self._apply_translation_mode()

    def _build_rotation_card(self, parent: ttk.Frame, row: int, column: int) -> None:
        card = self._card(parent, row, column, "Rotation", "rotation")
        self.rotation_metric = tk.StringVar(value="— RPM")
        self.rotation_detail = tk.StringVar(value="Disabled")
        ttk.Label(card, textvariable=self.rotation_metric, style="Metric.TLabel").grid(
            row=1, column=0, sticky="w"
        )
        # A fixed requested width prevents changing readings from resizing the
        # two-column controls area (and therefore the plot beside it).
        ttk.Label(
            card,
            textvariable=self.rotation_detail,
            style="Muted.TLabel",
            width=33,
            anchor="w",
        ).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(3, 0)
        )
        self.rotation_indicator=RotationIndicator(card)
        self.rotation_indicator.grid(row=3,column=0,columnspan=2,sticky="ew",pady=(4,0))
        ttk.Label(card, text="Target RPM", style="Muted.TLabel").grid(row=4, column=0, sticky="w", pady=(8, 0))
        self.rotation_target = ttk.Entry(card, width=9)
        self.rotation_target.insert(0, "10")
        self.rotation_target.grid(row=5, column=0, sticky="ew", padx=(0, 4))
        buttons = ttk.Frame(card, style="Card.TFrame")
        buttons.grid(row=5, column=1, sticky="ew", padx=(4, 0))
        buttons.columnconfigure(0, weight=1)
        buttons.columnconfigure(1, weight=1)
        self.rotation_start_button = ttk.Button(buttons, text="Set & enable",
                                                 style="Accent.TButton",
                                                 command=self._start_rotation)
        self.rotation_start_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.rotation_stop_button = ttk.Button(buttons, text="Safe stop", style="Danger.TButton",
                                                command=self._stop_rotation)
        self.rotation_stop_button.grid(row=0, column=1, sticky="ew", padx=(3, 0))
        self._gate(self.rotation_start_button, "rotation")
        self._gate(self.rotation_stop_button, "rotation")

    def _build_log(self, parent: ttk.Frame) -> ttk.Frame:
        frame = ttk.Frame(parent, style="Panel.TFrame", padding=(12, 8))
        frame.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, text="Session log", style="Panel.TLabel", font=SECTION_FONT).grid(
            row=0, column=0, sticky="w")
        self.log_text = tk.Text(frame, height=4, padx=8, pady=6, wrap="word",
                                font=MONO_FONT, state="disabled", **text_options(readonly=True))
        self.log_text.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        return frame

    def _translation_mode_changed(self) -> None:
        if getattr(self,"_growth_locked",False):
            self.translation_mode.set(self._translation_last_mode);return
        if self._step_running:
            self.translation_mode.set("step")
            return
        if self._jog_active:
            self._end_translation_jog()
        mode = self.translation_mode.get()
        if mode == "step":
            confirmed = messagebox.askyesno(
                "Select Step insertion?",
                "Step mode inserts the seed downward in up to 10 mm moves, with a 90 s "
                "stationary pause between moves.\n\nYou will enter the target and speed, "
                "review a fresh controller reading, and confirm again before motion starts.",
                parent=self,
            )
            if not confirmed:
                self.translation_mode.set(self._translation_last_mode)
                return
        if self.translation_mode.get() == "auto" and not self._translation_auto_initialized:
            latest = self._latest.get("translation")
            if isinstance(latest, TranslationSnapshot):
                self.translation_target_value.set(str(latest.position_mm))
                self._translation_auto_initialized = True
        self._apply_translation_mode()
        self._translation_last_mode = self.translation_mode.get()
        if self.translation_mode.get() == "step":
            self._open_step_setup()

    def _apply_translation_mode(self) -> None:
        mode = self.translation_mode.get()
        for widget in (self.translation_target_label, self.translation_target):
            widget.grid() if mode == "auto" else widget.grid_remove()
        self.move_button.grid_remove() if mode == "manual" else self.move_button.grid()
        self.move_button.configure(text="Setup…" if mode == "step" else "Move")
        self.translation_manual_hint.grid_remove() if mode == "auto" else self.translation_manual_hint.grid()
        self.translation_hint.set(
            "10 mm down · 90 s pause\nNot started · use Setup" if mode == "step" else
            "Hold an arrow to move.\nRelease to stop."
        )
        self.translation_speed.configure(textvariable=self.step_speed_value if mode == "step" else self.translation_speed_value)
        self.translation_speed.state(["disabled"] if mode == "step" else ["!disabled"])
        self._update_translation_speed_indicator()
        self._refresh_control_gates()

    def _translation_action(self) -> None:
        if self.translation_mode.get() == "step":
            self._open_step_setup()
        else:
            self._move_translation()

    def _open_step_setup(self) -> None:
        if getattr(self,"_growth_locked",False):return
        if self._step_running:
            return
        if not self.simulation and (self._hardware_limit_status is None or not self._hardware_limit_status.ready):
            messagebox.showinfo("Translation safety", "Verify hardware limits using Tools → Translation safety setup first.")
            return
        if (self._switching_session or self._translation_interlock
                or "translation" not in self.writable_devices):
            messagebox.showinfo("Step insertion unavailable",
                                "Connect translation, unlock its controls, and wait for the position safety check.")
            return
        minimum, maximum = self.connection_settings.minimum_position, self.connection_settings.maximum_position
        if (minimum is None or maximum is None or not minimum.is_finite()
                or not maximum.is_finite() or minimum >= maximum):
            messagebox.showerror("Step insertion unavailable", "Measured travel limits must be configured first.")
            return
        if self._step_dialog is not None:
            self._step_dialog.lift()
            return
        self._step_setup_id += 1
        self._step_dialog = StepSetupDialog(
            self, self.connection_settings.minimum_position, self.connection_settings.maximum_position,
            speed=self.step_speed_value.get(), on_refresh=self._load_step_position,
            on_review=self._review_step_plan, on_cancel=self._close_step_setup,
        )
        self._load_step_position()

    def _load_step_position(self) -> None:
        if self._step_dialog is None:
            return
        self._step_dialog.set_busy(True)
        if not self._submit("translation", f"step position {self._step_setup_id}",
                            lambda axis: axis.sample_step_position()):
            self._step_dialog.set_error("Translation is unavailable; reconnect before continuing.")

    def _close_step_setup(self) -> None:
        self._step_setup_id += 1  # Ignore late preparation results from a dismissed dialog.
        if self._step_dialog is not None:
            self._step_dialog.destroy()
            self._step_dialog = None

    def _review_step_plan(self, target: Decimal, speed: Decimal) -> None:
        if self._step_dialog is None:
            return
        self._step_dialog.set_busy(True)
        if not self._submit("translation", f"step plan {self._step_setup_id}",
                            lambda axis: axis.prepare_step_plan(target, speed)):
            self._step_dialog.set_error("Could not request a fresh Step plan.")

    def _confirm_step_plan(self, plan: StepPlan) -> None:
        if self._step_dialog is None:
            return
        self._step_dialog.set_busy(False)
        estimate = max(1, round(plan.estimated_seconds / 60))
        approved = messagebox.askyesno(
            "Begin stepped seed insertion?",
            f"Current: {plan.start_mm:+.3f} mm\nTarget: {plan.target_mm:+.3f} mm (DOWN)\n"
            f"Moving speed: {plan.speed_mm_per_min:.6f} mm/min\n"
            f"{len(plan.waypoints)} moves, each at most 10 mm; 90 s pauses between moves.\n"
            f"Estimated duration: about {estimate} min, plus arrival confirmation.\n\n"
            "Motion starts after this confirmation. Visually supervise seed insertion; "
            "Stop cancels the remaining sequence. The 90 s recipe does not measure seed temperature.",
            parent=self._step_dialog, icon="warning",
        )
        if not approved:
            return
        self.step_speed_value.set(str(plan.requested_speed))
        permit = StepPermit(time.monotonic())
        self._step_permit = permit
        self._step_running = self._step_start_pending = True
        self._last_step_phase = "starting"
        self.translation_hint.set("10 mm down · 90 s pause\nStarting…")
        self._close_step_setup()
        self._refresh_control_gates()
        if not self._submit("translation", "start step insertion", lambda axis: axis.start_step(plan, permit)):
            permit.cancelled.set()
            self._step_running = self._step_start_pending = False
            self.translation_hint.set("Step did not start · see log")
            self._refresh_control_gates()

    def _cancel_step_run(self) -> None:
        if self._step_permit is not None:
            self._step_permit.cancelled.set()
        self._step_start_pending = False
        self.translation_hint.set("Stopping Step insertion…")
        self._submit("translation", "stop step insertion", lambda axis: axis.stop_step_sequence())

    def _show_step_progress(self, progress: StepProgress, *, stationary: bool = False) -> None:
        permit = self._step_permit
        if permit is not None and progress.run_id != permit.run_id and not permit.cancelled.is_set():
            return
        if self._step_start_pending and not progress.active:
            return
        if progress.active:
            self._step_start_pending = False
            self._step_running = True
        if progress.phase != self._last_step_phase:
            self._last_step_phase = progress.phase
            if progress.phase != "idle":
                self._log(f"Step {progress.step}/{progress.total}: {progress.message}",
                          error=progress.phase == "fault")
        if self.translation_mode.get() == "step":
            detail = {
                "idle": "Not started · use Setup",
                "moving": f"Step {progress.step}/{progress.total} · moving",
                "waiting": f"Step {progress.step}/{progress.total} · wait {progress.wait_seconds} s",
                "complete": "Target reached · complete",
                "stopped": "Stopped · sequence cancelled",
                "fault": "Step fault · see log",
            }.get(progress.phase, progress.phase)
            self.translation_hint.set("10 mm down · 90 s pause\n" + detail)
        if not progress.active and stationary:
            self._step_running = False
            # The worker owns completion. Presentation never cancels a permit.
            self._step_permit = None
        self._refresh_control_gates()

    def _update_translation_speed_indicator(self, *_args: object) -> None:
        badge = self.translation_speed_badge
        if badge is None or not badge.winfo_exists():
            return
        try:
            value = self.step_speed_value if self.translation_mode.get() == "step" else self.translation_speed_value
            speed = Decimal(value.get().strip())
        except InvalidOperation:
            text, color = "● INVALID", RED
        else:
            if not Decimal("1") <= speed <= Decimal("120"):
                text, color = "● OUT OF RANGE", RED
            elif speed <= Decimal("10"):
                text, color = "● SLOW", GREEN
            elif speed < Decimal("100"):
                text, color = "● MODERATE", AMBER
            else:
                text, color = "● FAST", RED
        badge.set(text, color)

    def _open_translation_calibration(self) -> None:
        if getattr(self,"_growth_locked",False):return
        if not self.simulation and (self._hardware_limit_status is None or not self._hardware_limit_status.ready
                                    or self._limit_dialog is not None):
            messagebox.showinfo("Translation safety", "Hardware limits must be verified before calibration. "
                                "Use Tools → Translation safety setup.")
            return
        if self._step_running:
            messagebox.showinfo("Step insertion active", "Stop Step insertion before calibration.")
            return
        if self._calibration_dialog is not None and self._calibration_dialog.winfo_exists():
            self._calibration_dialog.lift()
            return
        if not self.simulation:
            proceed = messagebox.askyesno(
                "Translation calibration",
                "This calibration tool intentionally operates without measured software "
                "travel limits. Keep the mechanism in view and release the button before "
                "any obstruction. Continue?",
                icon="warning",
            )
            if not proceed:
                return
        dialog = tk.Toplevel(self)
        self._calibration_dialog = dialog
        dialog.title("Translation calibration")
        dialog.configure(background=BG)
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()

        body = ttk.Frame(dialog, style="Panel.TFrame", padding=22)
        body.pack(fill="both", expand=True, padx=1, pady=1)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        ttk.Label(
            body,
            text="Translation calibration",
            style="Panel.TLabel",
            font=HEADING_FONT,
        ).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(
            body,
            text="Visually supervise the mechanism continuously. Motion stops when "
                 "the button is released or the pointer leaves it.",
            style="Panel.TLabel",
            foreground=RED,
            wraplength=480,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(5, 16))
        ttk.Label(body, text="Controller position", style="Panel.TLabel").grid(
            row=2, column=0, sticky="w"
        )
        ttk.Label(
            body,
            textvariable=self._calibration_position,
            style="Panel.TLabel",
            font=METRIC_FONT,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 14))
        ttk.Label(body, text="Fixed calibration speed: 120 mm/min",
                  style="Panel.TLabel").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )
        up = ttk.Button(body, text="▲  Hold Up", style="Accent.TButton")
        down = ttk.Button(body, text="▼  Hold Down", style="Accent.TButton")
        up.grid(row=5, column=0, sticky="ew", padx=(0, 4))
        down.grid(row=5, column=1, sticky="ew", padx=(4, 0))
        for button, direction in ((up, 1), (down, -1)):
            button.bind(
                "<ButtonPress-1>",
                lambda _event, selected=direction: self._start_calibration_jog(selected),
            )
            button.bind("<ButtonRelease-1>", lambda _event: self._stop_calibration_jog())
            button.bind("<Leave>", lambda _event: self._stop_calibration_jog())
            self._calibration_motion_buttons[direction] = button
            if "translation" not in self.writable_devices:
                button.state(["disabled"])
        reference = ttk.Button(
            body,
            text="Set current position as 0 mm",
            command=self._set_translation_reference_zero,
        )
        reference.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(12, 5))
        if "translation" not in self.writable_devices:
            reference.state(["disabled"])
        ttk.Button(body, text="Close", command=self._close_translation_calibration).grid(
            row=7, column=0, columnspan=2, sticky="ew", pady=(4, 0)
        )
        dialog.protocol("WM_DELETE_WINDOW", self._close_translation_calibration)
        self._refresh_control_gates()

    def _start_calibration_jog(self, direction: int) -> None:
        if self._calibration_jog_active or "translation" not in self.writable_devices:
            return
        if not self.simulation and (self._hardware_limit_status is None or not self._hardware_limit_status.allows(direction)):
            return
        self._calibration_jog_active = True
        self._calibration_jog_direction = direction
        cancel = Event()
        self._calibration_jog_cancel = cancel
        self._calibration_waiting_for_stop = False
        self._calibration_waiting_for_position = False
        def start(axis):
            if cancel.is_set():
                return
            axis.verify_configuration()
            if not cancel.is_set():
                axis.start_velocity(direction * Decimal("120"), profile=MotionProfile.SETUP)

        self._submit(
            "translation",
            "calibration jog up" if direction > 0 else "calibration jog down",
            start,
        )

    def _stop_calibration_jog(self) -> None:
        if getattr(self, "_calibration_jog_cancel", None) is not None:
            self._calibration_jog_cancel.set()
        if not self._calibration_jog_active:
            return
        self._calibration_jog_active = False
        self._calibration_jog_direction = 0
        self._calibration_waiting_for_stop = True
        self._submit("translation", "stop calibration jog", lambda axis: axis.stop())

    def _set_translation_reference_zero(self) -> None:
        if not self._confirm_physical(
            "Replace the controller's current position reference with 0 mm?"
        ):
            return

        def stop_and_set_zero(axis):
            axis.stop()
            return axis.set_reference_mm(0)

        self._submit(
            "translation",
            "set reference zero",
            stop_and_set_zero,
        )

    def _close_translation_calibration(self) -> bool:
        self._stop_calibration_jog()
        if "translation" not in self.workers:
            if self._calibration_dialog is not None:
                self._calibration_dialog.destroy()
                self._calibration_dialog = None
            return True
        if self._calibration_waiting_for_stop or self._calibration_waiting_for_position:
            messagebox.showinfo(
                "Confirming translation position",
                "Calibration motion has been stopped. Wait for the next live position "
                "reading, then close calibration again.",
                parent=self._calibration_dialog,
            )
            return False
        latest = self._latest.get("translation")
        if self._calibration_jog_active:
            return False
        if not isinstance(latest, TranslationSnapshot):
            messagebox.showwarning(
                "Translation position unavailable",
                "Wait for a current translation-position reading before closing calibration.",
                parent=self._calibration_dialog,
            )
            return False
        recovery = translation_recovery_target(
            latest.position_mm,
            self.connection_settings.minimum_position,
            self.connection_settings.maximum_position,
        )
        if recovery is not None:
            target, direction = recovery
            messagebox.showwarning(
                "Translation outside safe range",
                f"The current position is {latest.position_mm} mm, outside "
                f"[{self.connection_settings.minimum_position}, "
                f"{self.connection_settings.maximum_position}] mm.\n\n"
                f"Move {direction} to {target} mm or farther inside the permitted "
                "range before leaving calibration.",
                parent=self._calibration_dialog,
            )
            return False
        if self._calibration_dialog is not None:
            self._calibration_dialog.destroy()
            self._calibration_dialog = None
        return True

    def _gate(self, button: ttk.Button, device: str) -> None:
        buttons = self._gated_buttons.setdefault(device, [])
        if button not in buttons:
            buttons.append(button)
        self._refresh_control_gates()

    def _refresh_control_gates(self) -> None:
        growth_locked=getattr(self,"_growth_locked",False)
        for device, buttons in self._gated_buttons.items():
            enabled = (
                not self._switching_session
                and not growth_locked
                and not self._translation_interlock
                and device in self.workers
                and device in self.writable_devices
            )
            live_buttons = [button for button in buttons if button.winfo_exists()]
            self._gated_buttons[device] = live_buttons
            for button in live_buttons:
                button_enabled = enabled
                if device == "generator" and button is getattr(self, "output_on_button", None):
                    button_enabled = enabled and getattr(self, "_generator_enable_ready", False)
                if device == "generator" and button is getattr(self, "output_off_button", None):
                    button_enabled = (not growth_locked and not self._switching_session
                                      and device in self.workers and device in self.writable_devices)
                if device == "translation":
                    if not self.simulation:
                        status = getattr(self, "_hardware_limit_status", None)
                        button_enabled = enabled = (enabled and status is not None and status.ready
                                                    and getattr(self, "_limit_dialog", None) is None)
                    manual = self.translation_mode.get() == "manual"
                    if button in (self.jog_up_button, self.jog_down_button):
                        button_enabled = enabled and manual and not self._step_running
                        if button_enabled and not self.simulation:
                            button_enabled = status.allows(1 if button is self.jog_up_button else -1)
                    elif button is self.move_button:
                        button_enabled = enabled and not manual and not self._step_running
                        if button_enabled and not self.simulation and self.translation_mode.get() == "step":
                            button_enabled = status.allows(-1)
                    elif button is self.translation_stop_button:
                        button_enabled = (not growth_locked and not self._switching_session and device in self.workers
                                          and device in self.writable_devices)
                button.state(["!disabled"] if button_enabled else ["disabled"])
        for button in self.translation_mode_buttons:
            button.state(["disabled"] if growth_locked or self._step_running or self._switching_session else ["!disabled"])
        for name in ("power_target","power_slope","rotation_target","translation_target","translation_speed"):
            widget=getattr(self,name,None)
            if growth_locked and widget is not None and widget.winfo_exists():widget.state(["disabled"])
        for direction, button in getattr(self, "_calibration_motion_buttons", {}).items():
            status = getattr(self, "_hardware_limit_status", None)
            enabled = (not growth_locked and not self._switching_session and "translation" in self.writable_devices
                       and (self.simulation or status is not None and status.allows(direction)))
            if button.winfo_exists():
                button.state(["!disabled"] if enabled else ["disabled"])

    def _refresh_mode_badge(self) -> None:
        if self.simulation:
            text, color = "SIMULATION", GREEN
        elif self.controls_enabled:
            text, color = "PHYSICAL · CONTROLS UNLOCKED", AMBER
        else:
            text, color = "PHYSICAL · MONITOR ONLY", BLUE
        self.mode_badge.configure(text=f"  {text}  ", bg=color)

    def _open_connection_setup(self) -> None:
        if getattr(self,"_growth_locked",False):
            messagebox.showinfo("Growth demo active","End the demo before changing connections.",parent=self);return
        if self.session_builder is None or self._switching_session:
            return
        if self._connection_dialog is not None:
            self._connection_dialog.lift()
            return
        dialog = tk.Toplevel(self)
        self._connection_dialog = dialog
        dialog.title("Connection setup")
        dialog.configure(background=BG)
        dialog.resizable(True, True)
        dialog.geometry(f"{min(820, self.winfo_screenwidth() - 100)}x{min(900, self.winfo_screenheight() - 140)}")
        dialog.transient(self)
        dialog.grab_set()
        dialog.protocol("WM_DELETE_WINDOW", self._close_connection_setup)

        panel = ScrollablePanel(
            dialog, width=780, height=820, background=PANEL, content_style="Panel.TFrame",
        )
        panel.pack(fill="both", expand=True, padx=1, pady=1)
        body = panel.content
        body.configure(padding=20)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text="Physical device connections", style="Panel.TLabel",
                  font=HEADING_FONT).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 5)
        )
        ttk.Label(
            body,
            text="Detect devices after changing adapters. Review the results, then Connect physical.",
            style="Panel.TLabel",
            foreground=MUTED,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 15))

        settings = replace(
            self.connection_settings,
            minimum_position=self._physical_translation_limits[0],
            maximum_position=self._physical_translation_limits[1],
        )
        fields: dict[str, ttk.Entry] = {}
        definitions = (
            ("generator_port", "Generator serial port", settings.generator_port),
            ("balance_port", "Balance serial port", settings.balance_port),
            ("rotation_port", "Rotation serial port", settings.rotation_port),
            ("translation_host", "Translation host", settings.translation_host),
            ("translation_port", "Translation TCP port", str(settings.translation_port)),
            ("minimum_position", "Minimum position (mm)", "" if settings.minimum_position is None else str(settings.minimum_position)),
            ("maximum_position", "Maximum position (mm)", "" if settings.maximum_position is None else str(settings.maximum_position)),
            ("maximum_power", "Power / PDC ceiling (%)", str(settings.maximum_power)),
            ("maximum_voltage", "UDC voltage ceiling (%)", str(settings.maximum_voltage)),
            ("load_warning_percent", "Load-change warning (%)", str(settings.load_warning_percent)),
        )
        for row, (key, label, value) in enumerate(definitions, start=2):
            ttk.Label(body, text=label, style="Panel.TLabel").grid(
                row=row, column=0, sticky="w", padx=(0, 18), pady=4
            )
            locked = key in {"minimum_position", "maximum_position"}
            entry = ttk.Entry(
                body,
                width=34,
                style="Locked.TEntry" if locked else "TEntry",
            )
            entry.insert(0, value)
            if locked:
                entry.state(["readonly"])
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            fields[key] = entry

        allow_controls = tk.BooleanVar(value=settings.allow_controls)
        controls_checkbox = tk.Checkbutton(
            body,
            text="Allow physical controls after Connect physical (confirmation required)",
            variable=allow_controls,
            bg=PANEL,
            fg=AMBER,
            activebackground=PANEL,
            activeforeground=AMBER,
            selectcolor=BG,
            font=SMALL_BOLD_FONT,
        )
        controls_checkbox.grid(row=12, column=0, columnspan=2, sticky="w", pady=(13, 4))
        ttk.Label(
            body,
            text="Physical travel limits are locked; calibration may cross them, normal movement may not.",
            style="Panel.TLabel",
            foreground=MUTED,
        ).grid(row=13, column=0, columnspan=2, sticky="w", pady=(0, 15))

        scan = ttk.Frame(body, style="Panel.TFrame")
        scan.grid(row=14, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        scan.columnconfigure(1, weight=1)
        self._connection_fields = fields
        self._connection_scan_button = ttk.Button(
            scan, text="Detect devices", command=self._toggle_device_discovery,
        )
        self._connection_scan_button.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self._connection_scan_status = tk.StringVar(
            value="Scanning…" if self._discovery_active else "Read-only identification · macOS / Windows"
        )
        ttk.Label(
            scan, textvariable=self._connection_scan_status, style="Panel.TLabel",
            wraplength=420,
        ).grid(row=0, column=1, sticky="w")
        help_banner = ttk.Frame(body, style="Panel.TFrame", padding=(8, 8))
        help_banner.grid(row=15, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        help_banner.columnconfigure(0, weight=1)
        ttk.Label(
            help_banner,
            text="Translation not detected. Open Network setup help to configure the Ethernet link.",
            foreground=AMBER, style="Panel.TLabel", wraplength=620,
            font=SMALL_BOLD_FONT,
        ).grid(row=0, column=0, sticky="w")
        self._translation_help_banner = help_banner
        self._refresh_translation_help_banner()
        report_frame = ttk.Frame(body, style="Panel.TFrame")
        report_frame.grid(row=16, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self._connection_scan_report = tk.Text(
            report_frame, width=78, height=7, wrap="word", font=MONO_FONT,
            padx=8, pady=8, **text_options(readonly=True),
        )
        self._connection_scan_report.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(report_frame, command=self._connection_scan_report.yview)
        scrollbar.pack(side="right", fill="y")
        self._connection_scan_report.configure(yscrollcommand=scrollbar.set)
        self._set_discovery_report(self._discovery_report)

        buttons = ttk.Frame(body, style="Panel.TFrame")
        buttons.grid(row=17, column=0, columnspan=2, sticky="ew")
        buttons.columnconfigure(0, weight=1)

        def optional_decimal(key: str) -> Decimal | None:
            value = fields[key].get().strip()
            if not value:
                return None
            try:
                return Decimal(value)
            except InvalidOperation as error:
                raise ValueError(f"{key.replace('_', ' ').title()} must be a number") from error

        def connect_physical() -> None:
            if self._discovery_active:
                return
            try:
                tcp_port = int(fields["translation_port"].get().strip())
                minimum = optional_decimal("minimum_position")
                maximum = optional_decimal("maximum_position")
                maximum_power = optional_decimal("maximum_power")
                maximum_voltage = optional_decimal("maximum_voltage")
                warning = optional_decimal("load_warning_percent")
                if maximum_voltage is None or not maximum_voltage.is_finite() or not 0 < maximum_voltage <= 100:
                    raise ValueError("UDC voltage ceiling must be greater than 0 and at most 100")
                if warning is None or not warning.is_finite() or not 5 <= warning <= 200:
                    raise ValueError("Load warning must be between 5 and 200 percent")
                if maximum_power is None or not Decimal("0") < maximum_power <= Decimal("100"):
                    raise ValueError("Maximum power must be greater than 0 and at most 100")
                if (minimum is None) != (maximum is None):
                    raise ValueError("Enter both translation travel limits, or leave both empty")
                if minimum is not None and maximum is not None and minimum >= maximum:
                    raise ValueError("Minimum position must be lower than maximum position")
                if not 1 <= tcp_port <= 65535:
                    raise ValueError("Translation TCP port must be between 1 and 65535")
                selected = ConnectionSettings(
                    generator_port=fields["generator_port"].get().strip(),
                    balance_port=fields["balance_port"].get().strip(),
                    rotation_port=fields["rotation_port"].get().strip(),
                    translation_host=fields["translation_host"].get().strip(),
                    translation_port=tcp_port,
                    minimum_position=minimum,
                    maximum_position=maximum,
                    maximum_power=maximum_power,
                    maximum_voltage=maximum_voltage,
                    load_warning_percent=warning,
                    allow_controls=allow_controls.get(),
                )
            except ValueError as error:
                messagebox.showerror("Invalid connection settings", str(error), parent=dialog)
                return
            self._close_connection_setup()
            self._switch_session(False, selected)

        demo_button = ttk.Button(buttons, text="Use demo", command=lambda: (
            self._close_connection_setup(), self._switch_session(True, self.connection_settings)
        ))
        ttk.Button(
            buttons, text="Network setup help…", command=self._show_translation_network_help,
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))
        demo_button.grid(row=0, column=1, sticky="w")
        ttk.Button(buttons, text="Cancel", command=self._close_connection_setup).grid(
            row=0, column=2, padx=8
        )
        connect_button = ttk.Button(buttons, text="Connect physical", style="Accent.TButton",
                                    command=connect_physical)
        connect_button.grid(row=0, column=3)
        self._connection_actions = [demo_button, connect_button, controls_checkbox]
        self._set_discovery_busy(self._discovery_active)

    def _close_connection_setup(self) -> None:
        if self._discovery_active:
            self._discovery_cancel.set()
        if self._connection_dialog is not None:
            self._connection_dialog.destroy()
        self._connection_dialog = None
        self._connection_fields = {}
        self._connection_actions = []
        self._connection_scan_button = None
        self._connection_scan_status = None
        self._connection_scan_report = None
        self._translation_help_banner = None

    def _refresh_translation_help_banner(self) -> None:
        if self._translation_help_banner is not None:
            if self._translation_help_needed:
                self._translation_help_banner.grid()
            else:
                self._translation_help_banner.grid_remove()

    def _show_translation_network_help(self) -> None:
        parent = self._connection_dialog or self
        host, port = self._discovery_translation_target
        host_entry = self._connection_fields.get("translation_host")
        if host_entry is not None and host_entry.get().strip():
            host = host_entry.get().strip()
        port_entry = self._connection_fields.get("translation_port")
        if port_entry is not None:
            try:
                selected_port = int(port_entry.get().strip())
                if 1 <= selected_port <= 65535:
                    port = selected_port
            except ValueError:
                pass
        result = self._last_discovery_result
        instructions = translation_network_help(
            host, port, result.interfaces if result is not None else (), platform=sys.platform,
        )
        dialog = tk.Toplevel(parent)
        dialog.title("Translation · Ethernet setup")
        dialog.configure(background=BG)
        dialog.transient(parent)
        dialog.geometry("680x540")
        dialog.minsize(520, 360)
        body = ttk.Frame(dialog, style="Panel.TFrame", padding=16)
        body.pack(fill="both", expand=True)
        body.rowconfigure(1, weight=1)
        body.columnconfigure(0, weight=1)
        ttk.Label(
            body, text="Configure the computer's Ethernet adapter", style="Panel.TLabel",
            font=SECTION_FONT,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        text = tk.Text(
            body, wrap="word", width=70, height=20,
            padx=10, pady=10, font=BODY_FONT, **text_options(readonly=True),
        )
        text.insert("1.0", instructions)
        text.configure(state="disabled")
        text.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(body, command=text.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        text.configure(yscrollcommand=scrollbar.set)
        buttons = ttk.Frame(body, style="Panel.TFrame")
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        buttons.columnconfigure(0, weight=1)

        def copy() -> None:
            self.clipboard_clear()
            self.clipboard_append(instructions)
            copy_button.configure(text="Copied")

        def close() -> None:
            dialog.destroy()
            if self._connection_dialog is not None:
                self._connection_dialog.grab_set()

        copy_button = ttk.Button(buttons, text="Copy instructions", command=copy)
        copy_button.grid(row=0, column=0, sticky="w")
        ttk.Button(buttons, text="Done", command=close).grid(row=0, column=1)
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.grab_set()

    def _set_discovery_report(self, report: str) -> None:
        self._discovery_report = report
        if self._connection_scan_report is not None:
            self._connection_scan_report.configure(state="normal")
            self._connection_scan_report.delete("1.0", "end")
            self._connection_scan_report.insert("1.0", report)
            self._connection_scan_report.configure(state="disabled")

    def _set_discovery_busy(self, busy: bool) -> None:
        for key, entry in self._connection_fields.items():
            if key not in {"minimum_position", "maximum_position"}:
                entry.state(["disabled"] if busy else ["!disabled"])
        for button in self._connection_actions:
            button.configure(state="disabled" if busy else "normal")
        if self._connection_scan_button is not None:
            self._connection_scan_button.configure(text="Cancel scan" if busy else "Detect devices")

    def _toggle_device_discovery(self) -> None:
        if self._discovery_active:
            self._discovery_cancel.set()
            if self._connection_scan_status is not None:
                self._connection_scan_status.set("Cancelling…")
            return
        try:
            host = self._connection_fields["translation_host"].get().strip()
            port = int(self._connection_fields["translation_port"].get().strip())
            if not 1 <= port <= 65535:
                raise ValueError("Translation TCP port must be between 1 and 65535")
        except ValueError as error:
            messagebox.showerror("Invalid connection settings", str(error), parent=self._connection_dialog)
            return
        self._begin_device_discovery(host, port)

    def _begin_device_discovery(self, host: str, port: int, *, prefer_saved: bool = False) -> None:
        if self._discovery_active or self._switching_session or self._closing:
            return
        self._discovery_active = True
        self._discovery_cancel = Event()
        self._discovery_translation_target = (host or DEFAULT_TRANSLATION_HOST, port)
        cancel = self._discovery_cancel
        self._set_discovery_busy(True)
        self._set_discovery_report("Checking remembered endpoints first; only failed devices will be searched."
                                   if prefer_saved else "Scanning with read-only queries; existing monitoring continues.")
        self._log("Checking remembered device addresses…" if prefer_saved else
                  "Scanning serial ports and network adapters for supported instruments…")
        preferred_serial = {role: getattr(self.connection_settings, f"{role}_port")
                            for role in ("generator", "balance", "rotation")}
        reserved_serial = []
        reserved_translation = []
        if not self.simulation:
            active_settings = self._session_connection_settings
            for role in ("generator", "balance", "rotation"):
                if role in self.workers and self.workers[role].running:
                    reserved_serial.append(getattr(active_settings, f"{role}_port"))
            if "translation" in self.workers and self.workers["translation"].running:
                reserved_translation.append((
                    active_settings.translation_host,
                    active_settings.translation_port,
                ))
        target_events = self._discovery_events

        def progress(message: str) -> None:
            target_events.put(DeviceEvent.now("system", "device_scan_progress", message))

        def scan() -> None:
            try:
                result = self.device_discovery(
                    translation_host=host, translation_port=port,
                    reserved_serial=tuple(reserved_serial),
                    reserved_translation=tuple(reserved_translation),
                    cancel=cancel, progress=progress,
                    **({"prefer_saved": True, "preferred_serial": preferred_serial} if prefer_saved else {}),
                )
            except Exception as error:
                target_events.put(DeviceEvent.now("system", "device_scan_error", error))
            else:
                target_events.put(DeviceEvent.now("system", "device_scan_ready", result))

        Thread(target=scan, name="cz-device-discovery", daemon=True).start()

    def _finish_device_discovery(self, result: DiscoveredDevices) -> None:
        self._discovery_active = False
        self._set_discovery_busy(False)
        cancelled = result.cancelled or self._discovery_cancel.is_set()
        if not cancelled:
            self._last_discovery_result = result
            live_translation = (
                not self.simulation and "translation" in self.workers
                and self.workers["translation"].running
            )
            self._translation_help_needed = (
                not result.translations and not live_translation
            )
            self.connection_settings = discovered_connection_settings(
                self.connection_settings, result, keep_translation=live_translation,
            )
            if getattr(self, "_connection_cache_enabled", False):
                self._remember_connections(self._confirmed_addresses(result))
            for key in ("generator_port", "balance_port", "rotation_port", "translation_host", "translation_port"):
                entry = self._connection_fields.get(key)
                if entry is not None:
                    entry.delete(0, "end")
                    entry.insert(0, str(getattr(self.connection_settings, key)))
        report = replace(result, cancelled=cancelled).report()
        self._set_discovery_report(report)
        self._refresh_translation_help_banner()
        if self._connection_scan_status is not None:
            self._connection_scan_status.set(
                "Scan cancelled" if cancelled else
                "Translation not detected · open Network setup help" if self._translation_help_needed else
                "Scan complete · review results below"
            )
        self._log(report)

    @staticmethod
    def _confirmed_addresses(result: DiscoveredDevices) -> dict:
        if result.cancelled:
            return {}
        addresses = {f"{role}_port": getattr(result.serial, role)
                     for role in ("generator", "balance", "rotation") if getattr(result.serial, role)}
        if len(result.translations) == 1:
            endpoint = result.translations[0]
            addresses.update(translation_host=endpoint.host, translation_port=endpoint.port)
        return addresses

    def _remember_connections(self, updates: dict) -> None:
        if not updates or not getattr(self, "_connection_cache_enabled", False):
            return
        previous = self._saved_connection_addresses
        if all(previous.get(key) == value for key, value in updates.items()):
            return
        try:
            self._saved_connection_addresses = save_connection_addresses(
                updates, path=getattr(self, "_connection_cache_path", None))
            self._address_cache_warning = ""
        except (OSError, ValueError) as error:
            message = str(error)
            if message != self._address_cache_warning:
                self._log(f"Connected, but device addresses could not be saved: {error}", error=True)
                self._address_cache_warning = message

    def _switch_session(self, simulation: bool, settings: ConnectionSettings, *, confirm_controls: bool = True) -> None:
        if getattr(self,"_growth_locked",False):return
        trial_dialog=getattr(self,"_trial_dialog",None)
        if trial_dialog is not None and trial_dialog.winfo_exists() and trial_dialog._busy:
            messagebox.showinfo("Trial recording busy","Wait for the trial record to finish saving before changing connections.",parent=self);return
        current=self.events.trials.current if isinstance(self.events,SessionBackend) else None
        if current and current["state"]["status"]!="ended":
            messagebox.showinfo("Named trial recording","End the named trial record before changing connections. "
                "You can later review and link its recording through Calibrate…; outputs are never restored automatically.",parent=self);return
        if trial_dialog is not None and trial_dialog.winfo_exists():
            trial_dialog._close()
            if trial_dialog.winfo_exists():return
        if self.session_builder is None or self._switching_session or self._discovery_active:
            return
        # Demo calibration is local to its simulator, never a new physical range.
        settings = replace(settings, minimum_position=self._physical_translation_limits[0],
                           maximum_position=self._physical_translation_limits[1])
        if self._step_running:
            if not messagebox.askyesno("Cancel Step insertion?",
                                      "Cancel the remaining Step sequence and stop translation before changing connections?"):
                return
            if self._step_permit is not None:
                self._step_permit.cancelled.set()
        if not simulation and settings.allow_controls and confirm_controls:
            confirmed = messagebox.askyesno(
                "Unlock physical controls?",
                "Allow physical commands for the configured devices? Every command still "
                "requires confirmation.\n\nTranslation motion remains locked until its "
                "agreed limit settings have loaded and passed readback. Manual setup is "
                "available under Tools → Translation safety setup if restoration is needed.\n\nContinue?",
                icon="warning",
            )
            if not confirmed:
                return
        if self._calibration_dialog is not None:
            if not self._close_translation_calibration():
                return
        if self._limit_dialog is not None:
            self._close_limit_setup()
        self._switching_session = True
        if self._jog_active:
            self._end_translation_jog()
        self._jog_active = False
        self.connection_button.state(["disabled"])
        self.mode_badge.configure(text="  SWITCHING…  ", bg=AMBER)
        self._refresh_control_gates()
        self._log(f"Switching to {'demo' if simulation else 'physical'} mode…")
        old_workers = tuple(self.workers.values())
        old_events = self.events
        factory=getattr(self,"event_factory",None)
        new_events = factory(simulation,settings) if factory is not None else Queue(maxsize=512)
        resolve = not simulation and getattr(self, "_connection_cache_enabled", False)
        resolver = self.device_discovery if resolve else None
        requested_settings = settings
        cancel = self._session_connect_cancel = Event()
        progress_events = self._discovery_events if resolve else None

        def replace_session() -> None:
            try:
                if isinstance(new_events,SessionBackend):new_events.start()
                selected = requested_settings
                if resolve:
                    for worker in old_workers:
                        worker.stop(timeout_seconds=3.0)
                    if any(worker.running for worker in old_workers):
                        raise RuntimeError("Previous device connection is still closing; retry after it stops")
                    if isinstance(old_events,SessionBackend):old_events.close()
                    def progress(message):
                        progress_events.put(DeviceEvent.now("system", "connection_progress", message))
                    result = resolver(
                        translation_host=selected.translation_host, translation_port=selected.translation_port,
                        preferred_serial={role: getattr(selected, f"{role}_port") for role in ("generator", "rotation", "balance")},
                        prefer_saved=True, progress=progress, cancel=cancel,
                    )
                    if cancel.is_set() or result.cancelled:
                        if isinstance(new_events,SessionBackend):new_events.close()
                        return
                    selected = discovered_connection_settings(selected, result)
                    new_events.put(DeviceEvent.now("system", "addresses_verified", self._confirmed_addresses(result)))
                    new_events.put(DeviceEvent.now("system", "connection_report", result.report()))
                if cancel.is_set():
                    if isinstance(new_events,SessionBackend):new_events.close()
                    return
                new_workers, writable = self.session_builder(
                    simulation, selected, new_events
                )
                if not resolve:
                    for worker in old_workers:
                        worker.stop(timeout_seconds=3.0)
                    if any(getattr(worker,"running",False) for worker in old_workers):
                        raise RuntimeError("Previous device connection is still closing; retry after it stops")
                    if isinstance(old_events,SessionBackend):old_events.close()
            except Exception as error:
                if isinstance(new_events,SessionBackend):new_events.close()
                old_events.put(DeviceEvent.now("system", "session_error", error))
                return
            old_events.put(
                DeviceEvent.now(
                    "system",
                    "session_ready",
                    (simulation, selected, new_workers, writable, new_events),
                )
            )

        Thread(target=replace_session, name="cz-session-switch", daemon=True).start()

    def _report_shutdown_results(self):
        # The GUI queue stops draining on close, and is replaced on handoff.
        # These receipts remain available even if logging or rendering failed.
        errors = self.events.shutdown_errors if isinstance(self.events, SessionBackend) else {}
        for name, worker in getattr(self, "workers", {}).items():
            if getattr(worker, "shutdown_error", ""):
                errors[name] = worker.shutdown_error
        if errors:
            details = "\n".join(f"{name.title()} — {reason}" for name, reason in errors.items())
            messagebox.showerror("Equipment shutdown unconfirmed",
                "Check the equipment directly. The previous session could not confirm shutdown.\n\n"
                + details, parent=self)
        if isinstance(self.events, SessionBackend) and self.events.recorder.status.fault:
            messagebox.showerror("Recording incomplete",
                f"{self.events.recorder.status.fault}\n\n{self.events.recorder.path}", parent=self)

    def _finish_session_switch(self, payload: object) -> None:
        ControlDashboard._report_shutdown_results(self)
        simulation, settings, workers, writable, events = payload
        self.simulation = bool(simulation)
        self.connection_settings = settings
        self._session_connection_settings = settings
        self.maximum_power_percent = settings.maximum_power
        self._last_generator_interlock = ""
        self._last_cooling_review = False
        self._last_generator_recovery = (0, "")
        self._last_generator_advisories = (False,False)
        self.controls_enabled = self.simulation or settings.allow_controls
        self.workers = workers
        self.events = events
        if hasattr(self,"growth_workspace"):self.growth_workspace.set_demo_available(self.simulation)
        if hasattr(self,"growth_dashboard"):
            self._growth_view_live=False
            self.growth_dashboard.set_simulation(self.simulation)
            self.growth_dashboard.clear_run()
            self._switch_workspace(self._workspace_mode)
        self.writable_devices = set(writable)
        self._switching_session = False
        self._hardware_limit_status = None
        self._last_limit_message = ""
        self._step_running = self._step_start_pending = False
        if self._step_permit is not None:
            self._step_permit.cancelled.set()
        self._step_permit = None
        self._close_step_setup()
        self.translation_mode.set("manual")
        self._translation_last_mode = "manual"
        self._apply_translation_mode()
        self._translation_interlock = "translation" in workers
        self._translation_recovery_prompted = False
        self._translation_recovery_moving = False
        self.connection_button.state(["!disabled"])
        self.started_at = events.started_monotonic if isinstance(events,SessionBackend) else time.monotonic()
        self._latest.clear()
        self._display_failed.clear()
        self._generator_enable_ready = False
        self._translation_feedback_after = None
        self._power_actual.clear()
        self._power_setpoint.clear()
        self._weight.clear()
        self.process_chart.clear()
        self.generator_target_metric.set("— %")
        self.generator_setpoint_metric.set("— %")
        self.generator_actual_metric.set("— %")
        self.generator_detail.set("Waiting for generator")
        self.balance_metric.set("—")
        self.balance_detail.set("Waiting for balance")
        self.balance_dial.clear()
        self.translation_metric.set("— mm")
        self.translation_detail.set("0 mm/min")
        self.translation_ruler.set_reading(
            None, settings.minimum_position, settings.maximum_position, live=False,
        )
        self.translation_target_value.set("0")
        self._translation_auto_initialized = False
        self.rotation_metric.set("— RPM")
        self.rotation_detail.set("Disabled")
        self.rotation_indicator.clear()
        for name, variable in self._status_vars.items():
            state = "STARTING" if name in workers else "NOT CONFIGURED"
            variable.set(state)
            lamp = self._status_lamps.get(name)
            if lamp is not None:
                lamp.itemconfigure("lamp", fill=AMBER if name in workers else MUTED)
        self._refresh_mode_badge()
        self._refresh_control_gates()
        self._start_workers()

    def _session_switch_failed(self, error: object) -> None:
        ControlDashboard._report_shutdown_results(self)
        self._switching_session = False
        self.writable_devices = {name for name in self.writable_devices if self.workers[name].running}
        self.connection_button.state(["!disabled"])
        self._refresh_mode_badge()
        self._refresh_control_gates()
        self._log(f"Could not switch session: {error}", error=True)
        messagebox.showerror("Connection setup", str(error))

    def _start_workers(self) -> None:
        if isinstance(self.events,SessionBackend):
            self.events.put(DeviceEvent.now("system","session_configuration",self._session_connection_settings))
        self._log("Dashboard started; instrument access is serialized per device.")
        for worker in self.workers.values():
            worker.start()

    def _drain_events(self) -> None:
        if self._closing:
            return
        try:
            if self._step_permit is not None:
                self._step_permit.heartbeat(time.monotonic())
            for mailbox in (self._discovery_events, self.events):
                for _ in range(100):
                    if self._closing:
                        return
                    try:
                        event = mailbox.get_nowait()
                    except Empty:
                        break
                    try:
                        self._handle_event(event)
                    except Exception as error:
                        # Keep other devices refreshing. A broken display must
                        # never silently show a healthy LIVE state.
                        ControlDashboard._report_display_fault(self, event.device, error)
                    if event.kind == "session_ready":
                        break  # Discard the old session's remaining UI events.
            if (getattr(self, "_growth_view_live", False) and self._workspace_mode == "growth"
                    and time.monotonic() - self._growth_last_paint >= .5):
                self._growth_last_paint = time.monotonic()
                self.growth_dashboard.refresh()
        finally:
            if not self._closing:
                self.after(100, self._drain_events)

    def _report_display_fault(self, device, error):
        try:
            if device == "translation" and self._step_permit is not None:
                self._step_permit.cancelled.set()
            indicators = {"translation": "translation_ruler", "balance": "balance_dial",
                          "rotation": "rotation_indicator"}
            if hasattr(self, "_display_failed") and device in (*indicators, "generator"):
                self._display_failed.add(device)
            self._set_status(device, "DISPLAY ERROR", RED)
            if device == "generator" and hasattr(self, "_generator_enable_ready"):
                self._refresh_generator_header()
            if device in indicators:
                indicator = getattr(self, indicators[device], None)
                if indicator is not None:
                    indicator.mark_stale()
            self._log(f"{device.title()} display failed. Check feedback. {error}", error=True)
        except Exception:
            # Even the log widget may be unavailable.
            print(f"{device} display failed: {error}", file=sys.stderr)

    def _handle_event(self, event: DeviceEvent) -> None:
        if event.kind == "session_ready":
            self._finish_session_switch(event.payload)
        elif event.kind == "session_error":
            self._session_switch_failed(event.payload)
        elif event.kind == "cooling_trip":
            self._log(cooling_trip_message(event.payload), error=True)
            self._refresh_generator_header()
        elif event.kind == "command_blocked":
            self._log(f"Generator · {event.payload['label']} blocked. {event.payload['reason']}", error=True)
            self._refresh_generator_header()
        elif event.kind == "recording_fault":
            self._log(f"RECORDING FAULT: {event.payload}. Acquisition continues; recording is incomplete.",error=True)
            self._refresh_recording_status()
        elif event.kind == "backend_fault":
            self._log(f"Interface notification problem: {event.payload}. Check the recorded events for full details.",error=True)
            self._refresh_recording_status()
        elif event.kind == "addresses_verified":
            self._remember_connections(event.payload)
        elif event.kind == "connection_report":
            self._set_discovery_report(event.payload)
            self._log(event.payload)
        elif event.kind == "connection_progress":
            self.mode_badge.configure(text="  CONNECTING…  ", bg=AMBER)
            if self._connection_scan_status is not None:
                self._connection_scan_status.set(str(event.payload))
        elif event.kind == "device_scan_progress":
            if self._connection_scan_status is not None:
                self._connection_scan_status.set(str(event.payload))
        elif event.kind == "device_scan_ready":
            self._finish_device_discovery(event.payload)
        elif event.kind == "device_scan_error":
            self._discovery_active = False
            self._set_discovery_busy(False)
            self._set_discovery_report(f"Device scan failed: {event.payload}")
            if self._connection_scan_status is not None:
                self._connection_scan_status.set("Scan failed · connection fields unchanged")
            self._log(f"Device scan failed: {event.payload}", error=True)
        elif event.kind == "cancelled":
            self._log(f"{event.device.title()}: cancelled queued {event.payload} after Stop or safety fault", error=True)
            if event.device == "translation" and str(event.payload).startswith("hardware safety:") and self._limit_dialog is not None:
                self._limit_dialog.set_error("Queued setup action cancelled by a safety fault; review feedback and retry.")
            if event.device == "translation" and event.payload == "start step insertion":
                if self._step_permit is not None:
                    self._step_permit.cancelled.set()
                self._step_running = self._step_start_pending = False
                self.translation_hint.set("Step start cancelled by safety fault")
        elif event.kind == "state":
            if event.device=="rotation" and event.payload=="disconnected" and hasattr(self,"rotation_indicator"):
                self.rotation_indicator.mark_stale()
            if event.device == "translation" and event.payload == "disconnected":
                self.translation_ruler.mark_stale()
                self._hardware_limit_status = None
                self._refresh_control_gates()
            if event.device == "balance" and event.payload == "disconnected":
                self.balance_dial.mark_stale()
            self._set_status(
                event.device,
                str(event.payload).upper(),
                GREEN if event.payload == "connected" else RED,
            )
            self._log(f"{event.device.title()}: {event.payload}")
        elif event.kind == "error":
            if event.device == "generator" and hasattr(self, "_generator_enable_ready"):
                self._refresh_generator_header()
            if event.device=="rotation" and hasattr(self,"rotation_indicator"):self.rotation_indicator.mark_stale()
            if event.device == "translation":
                self.translation_ruler.mark_stale()
                self._hardware_limit_status = None
                if getattr(self, "_limit_dialog", None) is not None:
                    self._limit_dialog.set_error(event.payload)
                self._refresh_control_gates()
                if self._step_dialog is not None:
                    self._step_dialog.set_error(str(event.payload))
                if self._step_running:
                    if self._step_permit is not None:
                        self._step_permit.cancelled.set()
                    self._step_start_pending = False
                    self.translation_hint.set("Step fault · awaiting stopped feedback")
            if event.device == "balance":
                self.balance_dial.mark_stale()
            self._set_status(event.device, "ERROR", RED)
            self._log(f"{event.device.title()} error: {event.payload}", error=True)
            if event.device == "translation" and self._translation_recovery_moving:
                self._translation_recovery_moving = False
                self._translation_recovery_prompted = True
        elif event.kind == "command":
            label = event.payload.get("label", "command") if isinstance(event.payload, dict) else "command"
            self._log(f"{event.device.title()}: {label} completed")
            if event.device == "translation" and event.monotonic_s is not None and label in {
                "start step insertion", "stop step insertion", "stop calibration jog", "set reference zero",
            }:
                self._translation_feedback_after = event.monotonic_s
            if event.device == "translation" and label == "stop calibration jog":
                self._calibration_waiting_for_stop = False
                self._calibration_waiting_for_position = True
            result = event.payload.get("result") if isinstance(event.payload, dict) else None
            if isinstance(result, LimitStatus):
                if self._limit_dialog is not None:
                    self._limit_dialog.set_busy(False)
                self._show_limit_status(result)
            if isinstance(result, StepFeedback) and label == f"step position {self._step_setup_id}" and self._step_dialog is not None:
                self._step_dialog.set_feedback(result)
            elif isinstance(result, StepPlan) and label == f"step plan {self._step_setup_id}" and self._step_dialog is not None:
                self._confirm_step_plan(result)
            elif isinstance(result, StepProgress):
                if self._step_permit is None or result.run_id == self._step_permit.run_id:
                    self._step_start_pending = False
                    self._show_step_progress(result)
            if isinstance(result, RotationSnapshot):
                self._latest[event.device] = result
                self._set_status(event.device, "LIVE", GREEN)
                self._display_reading(event.device, result)
            elif isinstance(result, ReferenceUpdate):
                self._calibration_position.set(f"{result.new_reference_mm:+.3f} mm")
                if (
                    result.minimum_position_mm is not None
                    and result.maximum_position_mm is not None
                ):
                    self.connection_settings = replace(
                        self.connection_settings,
                        minimum_position=result.minimum_position_mm,
                        maximum_position=result.maximum_position_mm,
                    )
                    if not self.simulation:
                        self._physical_translation_limits = (result.minimum_position_mm, result.maximum_position_mm)
                        try:
                            save_translation_limits(result.minimum_position_mm, result.maximum_position_mm)
                        except OSError as error:
                            self._log(f"Could not save rebased translation limits: {error}", error=True)
                    self._log(
                        "Translation limits rebased to "
                        f"[{result.minimum_position_mm}, "
                        f"{result.maximum_position_mm}] mm."
                    )
                self.translation_ruler.set_reading(
                    result.new_reference_mm,
                    self.connection_settings.minimum_position,
                    self.connection_settings.maximum_position,
                )
                self.translation_target_value.set(str(result.new_reference_mm))
                self._translation_auto_initialized = True
        elif event.kind == "reading":
            if event.device == "translation":
                cutoff = getattr(self, "_translation_feedback_after", None)
                if cutoff is not None and (event.monotonic_s is None or event.monotonic_s <= cutoff):
                    return
            if not self.simulation and getattr(self, "_connection_cache_enabled", False):
                active = self._session_connection_settings
                if event.device in {"generator", "balance", "rotation"}:
                    self._remember_connections({f"{event.device}_port": getattr(active, f"{event.device}_port")})
                elif event.device == "translation":
                    self._remember_connections({"translation_host": active.translation_host, "translation_port": active.translation_port})
            self._latest[event.device] = event.payload
            if (event.device == "translation" and self._calibration_waiting_for_position
                    and isinstance(event.payload, TranslationSnapshot)
                    and not event.payload.error_code and event.payload.velocity_mm_per_min == 0):
                self._calibration_waiting_for_position = False
            self._set_status(event.device, "LIVE", GREEN)
            self._display_reading(event.device, event.payload)
            if hasattr(self, "_display_failed"):
                self._display_failed.discard(event.device)
            if event.device == "generator" and hasattr(self, "_generator_enable_ready"):
                self._refresh_generator_header()
            if event.device == "translation" and isinstance(
                event.payload, TranslationSnapshot
            ):
                self._check_translation_startup_safety(event.payload)

    def _check_translation_startup_safety(
        self, snapshot: TranslationSnapshot
    ) -> None:
        if not self._translation_interlock:
            return
        recovery = translation_recovery_target(
            snapshot.position_mm,
            self.connection_settings.minimum_position,
            self.connection_settings.maximum_position,
        )
        if recovery is None:
            self._translation_interlock = False
            self._translation_recovery_prompted = False
            self._translation_recovery_moving = False
            self._set_status("translation", "LIVE", GREEN)
            self._refresh_control_gates()
            self._log("Translation is inside the locked position range; physical motion also requires verified hardware limits.")
            return

        # Keep the original out-of-range interlock, but hardware commissioning
        # must precede any proposed automatic startup recovery.
        if not self.simulation and (self._hardware_limit_status is None or not self._hardware_limit_status.ready):
            return

        target, direction = recovery
        self._set_status(
            "translation",
            "RETURNING" if self._translation_recovery_moving else "OUTSIDE LIMIT",
            AMBER if self._translation_recovery_moving else RED,
        )
        if self._translation_recovery_moving or self._translation_recovery_prompted:
            return
        self._translation_recovery_prompted = True
        distance = abs(snapshot.position_mm - target)
        if "translation" not in self.writable_devices:
            messagebox.showwarning(
                "Translation recovery required",
                f"Translation starts at {snapshot.position_mm} mm, outside the locked "
                f"range [{self.connection_settings.minimum_position}, "
                f"{self.connection_settings.maximum_position}] mm.\n\n"
                "Reconnect with physical controls unlocked, or use Translation "
                "calibration. Other operations remain disabled.",
                parent=self,
            )
            return

        confirmed = messagebox.askyesno(
            "Return translation to safe range?",
            f"Translation starts at {snapshot.position_mm} mm, outside the locked "
            f"range [{self.connection_settings.minimum_position}, "
            f"{self.connection_settings.maximum_position}] mm.\n\n"
            f"Move {direction} by approximately {distance} mm to {target} mm at "
            f"{TRANSLATION_RECOVERY_SPEED_MM_PER_MIN} mm/min?\n\n"
            "No other operation will be enabled until translation is back inside.",
            icon="warning",
            parent=self,
        )
        if not confirmed:
            self._log(
                "Automatic translation recovery declined; safety interlock remains active.",
                error=True,
            )
            return

        self._translation_recovery_moving = True
        self._set_status("translation", "RETURNING", AMBER)
        self._submit(
            "translation",
            "startup safety recovery",
            lambda axis: (
                axis.verify_configuration(),
                axis.move_to_mm(
                    target,
                    TRANSLATION_RECOVERY_SPEED_MM_PER_MIN,
                    profile=MotionProfile.SETUP,
                ),
            ),
        )

    def _display_reading(self, device: str, snapshot: object) -> None:
        elapsed = time.monotonic() - self.started_at
        shared=isinstance(getattr(self,"events",None),SessionBackend)
        visible=getattr(self,"_workspace_mode","setup")=="setup"
        if isinstance(snapshot, GeneratorSnapshot):
            actual=snapshot.actual_control_power_percent
            working=snapshot.working_control_power_percent
            target=snapshot.target_power_percent
            for variable,value in ((self.generator_target_metric,target),(self.generator_setpoint_metric,working),
                                   (self.generator_actual_metric,actual)):
                variable.set(f"{value:.3f} %" if value is not None else "— %")
            ramp_state = "Ramping" if snapshot.ramp_active else "Holding"
            self.generator_detail.set(
                f"{ramp_state} · {snapshot.operating_state.name} · {snapshot.remote_label}" +
                (f"\n{snapshot.selected_mode.name} request {snapshot.setpoint_percent:.2f}% · U {snapshot.voltage_percent:.1f}% · I {snapshot.current_percent:.1f}% · PDC {snapshot.actual_power_percent:.1f}%"
                 if snapshot.voltage_percent is not None and snapshot.current_percent is not None else "")
            )
            if not shared:
                if actual is not None:self._power_actual.append(elapsed, float(actual))
                if working is not None:self._power_setpoint.append(elapsed, float(working))
            self._redraw_process_chart()
            fault_code = f"{snapshot.fault_function}{snapshot.fault_number:02d}"
            if snapshot.fault_number and not snapshot.fault_count:
                self._set_status("generator", f"CHECK {fault_code}", RED)
            elif snapshot.fault_count or snapshot.fault_number:
                self._set_status("generator", f"FAULT {fault_code}", RED)
            elif snapshot.output_interlock:
                self._set_status("generator", "REVIEW REQUIRED", AMBER)
            elif snapshot.load_warning or snapshot.control_note:
                self._set_status("generator", "LOAD WARNING" if snapshot.load_warning else "AT LIMIT", AMBER)
            if hasattr(self, "generator_safety_note"):
                self.generator_safety_note.set(
                    "Fault 51950: automatic reset and restart in progress. Use Output OFF to cancel."
                    if "automatic reset and restart in progress" in snapshot.output_interlock else
                    generator_interlock_message(snapshot)
                    if snapshot.fault_count or snapshot.fault_number else
                    f"Previous 51950 · {cooling_review_action(snapshot)}"
                    if snapshot.cooling_review_pending else
                    "Output interrupted: review the session log, return setpoint to zero, then explicitly enable."
                    if snapshot.output_interlock else
                    snapshot.load_warning or snapshot.control_note or
                    (f"Load change {snapshot.load_change_percent:+.1f}% · warning at {self.connection_settings.load_warning_percent}%"
                     if snapshot.load_change_percent is not None else
                     "The load warning learns normal conditions automatically once output is steady."))
                # Advisory transitions only: changing percentages must not flood
                # the log, raise a device error or request operator acknowledgement.
                active=(bool(snapshot.load_warning),bool(snapshot.control_note))
                previous=getattr(self,"_last_generator_advisories",(False,False))
                for index,(label,text) in enumerate((("Load warning",snapshot.load_warning),("Power limit",snapshot.control_note))):
                    if active[index] and not previous[index]:self._log(f"{label}: {text}")
                    elif previous[index] and not active[index]:self._log(f"{label} cleared")
                self._last_generator_advisories=active
            # Keep the original stop result (including any unconfirmed OFF)
            # separate from the current fault and log only transitions.
            interlock = snapshot.output_interlock
            if interlock and interlock != getattr(self, "_last_generator_interlock", ""):
                self._log(f"Output interlock recorded · {interlock}", error=True)
            self._last_generator_interlock = interlock
            if snapshot.cooling_review_pending and not getattr(self, "_last_cooling_review", False):
                self._log(generator_interlock_message(snapshot), error=True)
            self._last_cooling_review = snapshot.cooling_review_pending
            # Automatic 51950 recovery outcomes are logged once per change.
            recovery = (snapshot.recovery_count, snapshot.recovery_note)
            if recovery[1] and recovery != getattr(self, "_last_generator_recovery", (0, "")):
                self._log(f"{recovery[1]} Automatic resets this session: {recovery[0]}.")
            self._last_generator_recovery = recovery
        elif isinstance(snapshot, BalanceSnapshot):
            self.balance_metric.set(f"{snapshot.value} {snapshot.unit}")
            self.balance_detail.set("Stable" if snapshot.stable else "Changing")
            if visible:self.balance_dial.set_reading(snapshot.value, snapshot.unit, snapshot.stable)
            if not shared:self._weight.append(elapsed, float(snapshot.value))
            self.process_chart.right_unit = "balance weight (g)" if shared else f"balance weight ({snapshot.unit})"
            self._redraw_process_chart()
        elif isinstance(snapshot, TranslationSnapshot):
            self.translation_metric.set(f"{snapshot.position_mm:+.3f} mm")
            self._calibration_position.set(f"{snapshot.position_mm:+.3f} mm")
            safety = snapshot.limit_status
            detail = (f"error {snapshot.error_code}" if snapshot.error_code else
                      "Up/Down blocked" if safety is not None and safety.upper and safety.lower else
                      "Up blocked" if safety is not None and safety.upper else
                      "Down blocked" if safety is not None and safety.lower else "error 0")
            self.translation_detail.set(f"{snapshot.velocity_mm_per_min:+.3f} mm/min · {detail}")
            if visible:
                self.translation_ruler.set_reading(
                    snapshot.position_mm,self.connection_settings.minimum_position,self.connection_settings.maximum_position)
            if self.translation_mode.get() == "auto" and not self._translation_auto_initialized:
                self.translation_target_value.set(str(snapshot.position_mm))
                self._translation_auto_initialized = True
            if snapshot.error_code:
                self._set_status("translation", f"ERROR {snapshot.error_code}", RED)
            if snapshot.step_progress is not None:
                self._show_step_progress(snapshot.step_progress, stationary=snapshot.velocity_mm_per_min == 0)
                if snapshot.step_progress.phase == "fault":
                    self._set_status("translation", "STEP FAULT", RED)
            if snapshot.limit_status is not None:
                self._show_limit_status(snapshot.limit_status)
        elif isinstance(snapshot, RotationSnapshot):
            indicator=getattr(self,"rotation_indicator",None)
            if indicator is not None:
                worker=getattr(self,"workers",{}).get("rotation")
                indicator.stale_after=max(5,3*getattr(worker,"interval_seconds",1))
                event=self.events.latest("rotation") if shared else None
                indicator.set_reading(snapshot,event.monotonic_s if event is not None else None)
            tracking_error = snapshot.actual_rpm - snapshot.requested_rpm
            tracking = (
                f"Δ {tracking_error:+d} (within ±1 RPM)"
                if abs(tracking_error) <= 1
                else f"Δ {tracking_error:+d} RPM"
            )
            self.rotation_metric.set(f"{snapshot.actual_rpm:+d} RPM")
            self.rotation_detail.set(
                f"target {snapshot.requested_rpm:+d} · "
                f"{tracking} · "
                f"{'ON' if snapshot.enabled else 'OFF'}"
                + (f" · E{snapshot.error_bits:04X}" if snapshot.error_bits else "")
            )

    def _redraw_process_chart(self) -> None:
        if getattr(self,"_workspace_mode","setup")!="setup" or getattr(self,"_plot_pending",False):return
        self._plot_pending=True
        self.after(250,lambda:ControlDashboard._paint_process_chart(self))

    def _paint_process_chart(self) -> None:
        self._plot_pending=False
        if getattr(self,"_closing",False) or getattr(self,"_workspace_mode","setup")!="setup":return
        backend=self.events if isinstance(getattr(self,"events",None),SessionBackend) else None
        self.process_chart.set_series(
            (backend.history("power_actual"),backend.history("power_setpoint")) if backend else
                (self._power_actual.points(),self._power_setpoint.points()),
            (backend.history("weight_g"),) if backend else (self._weight.points(),),
        )

    def _show_recording(self) -> None:
        if not isinstance(self.events,SessionBackend):return
        if self._recording_dialog is not None and self._recording_dialog.winfo_exists():
            self._recording_dialog.lift();return
        self._recording_dialog=RecordingHistory(self,self.events,DualAxisTrendChart)

    def _show_trial(self):
        if not isinstance(self.events,SessionBackend) or self._switching_session:return
        if self._trial_dialog is not None and self._trial_dialog.winfo_exists():
            self._trial_dialog.lift();return
        from .trial_dialog import TrialDialog
        # Capture the frozen playback plan when applicable, otherwise current planner inputs.
        run=self.growth_dashboard.run if self._growth_view_live else None
        if run is None:self.growth_workspace._update()
        plan=run.plan if run is not None else self.growth_workspace._plan
        self._trial_dialog=TrialDialog(self,self.events,plan,self.connection_settings,
            on_power_ramp=self._calibration_power_ramp,on_power_hold=self._calibration_power_hold,
            power_gate=self._calibration_power_gate)

    def _calibration_power_gate(self,holding=False):
        if self._closing or self._switching_session:return "Session is closing or changing"
        if self._growth_locked:return "End growth playback before using manual calibration power"
        if "generator" not in self.workers or "generator" not in self.writable_devices:
            return "Generator controls are not unlocked on this connection"
        if not self.simulation and not self.controls_enabled:return "Unlock physical controls in Connection setup first"
        backend=self.events
        if not isinstance(backend,SessionBackend):return "No monitored session"
        if backend.regulation_active:return "Stop automatic regulation before taking manual power control"
        if holding:return ""
        if self._translation_interlock:return "Resolve the translation startup interlock first"
        dialog=getattr(self,"_trial_dialog",None)
        if dialog is not None and dialog._busy:return "Wait for the trial save / review operation to finish"
        if backend.fault:return "Recording or session health requires attention"
        from .calibration_live import live_observations
        live=live_observations(backend)
        if not live["monitoring"]:return "Fresh balance, position and power monitoring are required"
        generator=live["generator"]
        if generator is None:return "Generator feedback is unavailable"
        if generator.output_interlock:return "Generator interlock requires review before ramping"
        if generator.selected_mode.name!="UDC":return "Select UDC using Enable output in Manual setup first"
        if not self.simulation and generator.remote_label not in {"RS232","RS485"}:
            return "Generator panel is not configured for serial remote control"
        if generator.fault_count or generator.fault_number or not generator.ready:return "Generator is not ready or reports a fault"
        return ""

    def _calibration_power_ramp(self,target,slope):
        from .calibration_power import ramp_values
        try:
            target,slope=ramp_values(target,slope,self.maximum_power_percent)
            reason=self._calibration_power_gate(False)
            if reason:raise ValueError(reason)
        except ValueError as error:
            self._log(str(error),error=True);return False
        if not self._confirm_physical(f"Calibration: ramp generator to {target}% at {slope}%/hour? Monitoring stays active."):return False
        reason=self._calibration_power_gate(False)
        if reason:self._log(reason,error=True);return False
        backend=self.events
        def act(runtime):
            if self.events is not backend:raise ValueError("Calibration session changed")
            problem=self._calibration_power_gate(False)
            if problem:raise ValueError(problem)
            return runtime.start_ramp(target,slope)
        return self._submit("generator","start ramp",act,parameters={"origin":"calibration",
            "target_percent":target,"slope_percent_per_hour":slope})

    def _calibration_power_hold(self):
        reason=self._calibration_power_gate(True)
        if reason:self._log(reason,error=True);return False
        if not self._confirm_physical("Calibration: hold the generator at its current working setpoint? Monitoring continues."):return False
        reason=self._calibration_power_gate(True)
        if reason:self._log(reason,error=True);return False
        backend=self.events
        def act(runtime):
            if self.events is not backend or backend.regulation_active:raise ValueError("Power ownership changed; hold was not applied")
            return runtime.cancel_ramp()
        return self._submit("generator","hold ramp",act,parameters={"origin":"calibration"})

    def _refresh_recording_status(self) -> None:
        if not hasattr(self,"recording_var"):return
        if not isinstance(self.events,SessionBackend):
            self.recording_var.set("Recording pending");return
        fault=self.events.fault
        recording_fault=self.events.recorder.status.fault
        self.recording_var.set("Recording fault" if recording_fault else "Interface warning" if fault else
                               "Temporary · Demo" if self.simulation else "REC · Physical")
        self.recording_warning.set(f"Recording incomplete: {fault}" if recording_fault else
                                   f"Interface notifications: {fault}" if fault else "")
        label=getattr(self,"recording_warning_label",None)
        if label is not None:label.grid() if fault else label.grid_remove()

    def _set_status(self, device: str, state: str, color: str) -> None:
        variable = self._status_vars.get(device)
        if variable is None:
            return
        variable.set(state)
        lamp = self._status_lamps.get(device)
        if lamp is not None:
            lamp.itemconfigure("lamp", fill=color)

    def _submit(self, device: str, label: str, action, *, parameters=None) -> bool:
        urgent = (device == "translation" and label in {
            "stop", "release jog", "stop calibration jog", "stop step insertion",
            "hardware safety: cancel_limit_test", "cancel safety test on dialog close",
        }) or (device,label) in {("rotation","safe stop"),("generator","hold ramp"),("generator","output off")}
        if getattr(self,"_growth_locked",False):
            self._log("Manual operation blocked during growth playback. Use End demo in Growth control.",error=True)
            return False
        worker = self.workers.get(device)
        if worker is None:
            self._log(f"{device.title()} is not configured", error=True)
            return False
        try:
            if isinstance(getattr(self,"events",None),SessionBackend) and parameters is not None:
                self.events.put(DeviceEvent.now(device,"command_intent",{"label":label,"parameters":parameters}))
            if urgent:
                worker.submit(label, action, always_run=True)
            else:
                worker.submit(label, action)
        except Exception as error:
            self._log(str(error), error=True)
            return False
        return True

    @staticmethod
    def _decimal(entry: ttk.Entry, label: str) -> Decimal:
        try:
            return Decimal(entry.get().strip())
        except (InvalidOperation, ValueError) as error:
            raise ValueError(f"{label} must be a number") from error

    def _confirm_physical(self, action: str) -> bool:
        if self.simulation:
            return True
        trial=getattr(self,"_trial_dialog",None)
        parent=trial if trial is not None and trial.winfo_exists() else self
        return messagebox.askyesno(
            "Confirm physical command",
            f"{action}\n\nThis command will be sent to real equipment. "
            "Confirm the apparatus is clear and attended.",
            icon="warning",parent=parent,
        )

    def _start_ramp(self) -> None:
        try:
            target = percent_target(self.power_target.get(), self.maximum_power_percent)
            slope = self._decimal(self.power_slope, "Ramp slope")
            if not Decimal("0") <= target <= self.maximum_power_percent:
                raise ValueError(f"Target must be between 0 and {self.maximum_power_percent}%")
            if not slope.is_finite() or slope <= 0:
                raise ValueError("Ramp slope must be positive")
        except ValueError as error:
            messagebox.showerror("Invalid generator ramp", str(error))
            return
        if not self._confirm_physical(f"Ramp calculated power to {target}% at {slope} percentage points/hour using UDC feedback? This does not enable output."):
            return
        self._submit("generator", "start ramp",
                     lambda runtime: runtime.start_ramp(target, slope),
                     parameters={"power_basis":"U_percent*I_percent/100","target_percent":target,"slope_percent_per_hour":slope})

    def _reset_load_reference(self) -> None:
        if messagebox.askyesno(
            "Relearn normal load?",
            "The load warning automatically learns normal electrical behaviour once output is steady. "
            "Normally, no action is needed.\n\n"
            "After an expected change in operating conditions, this button replaces the old comparison "
            "with a new one learned from the next few seconds of steady output.\n\n"
            "This changes warnings only. It does not change the power target, ramp or voltage control. "
            "Relearning is recorded in the session log.\n\n"
            "Relearn normal load now?",
            parent=self, icon="question",
        ):
            self._submit("generator", "new load reference", lambda runtime: runtime.reset_load_reference(),
                         parameters={"reference_policy":"five seconds stable I/U; explicit operator reset"})

    def _review_cooling_fault(self) -> None:
        backend = self.events
        worker = self.workers.get("generator")

        def current_trip():
            if (not isinstance(backend, SessionBackend) or self.events is not backend or worker is None
                    or self.workers.get("generator") is not worker or self._closing or self._switching_session
                    or self._growth_locked or backend.regulation_active or self._translation_interlock
                    or "generator" not in self.writable_devices or not self.simulation and not self.controls_enabled):
                raise GeneratorReviewRequired("Cooling reset requires an unlocked manual generator session.")
            event = backend.device_state("generator")
            if (event is None or event.kind != "reading" or event.monotonic_s is None
                    or not 0 <= time.monotonic() - event.monotonic_s <= 3):
                raise GeneratorReviewRequired("Waiting for fresh generator feedback. Check the connection.")
            sample = event.payload
            if (not sample.cooling_review_required or
                    (sample.fault_count, sample.fault_function, sample.fault_number) != (1, 519, 50)):
                raise GeneratorReviewRequired("Reset requires exactly one current fault, 51950. Check the panel.")
            if sample.remote_label != "RS232":
                raise GeneratorReviewRequired("Cooling reset requires RS232 control.")
            if sample.operating_state.name != "OFF" or sample.switching_on or sample.setpoint_percent != 0:
                raise GeneratorReviewRequired("Use Output OFF to block output and zero the setpoint, then review again.")
            return sample.cooling_trip_id, sample.cooling_reset_review_id

        try:
            review = current_trip()
            if not messagebox.askyesno(
                    "Reset cooling fault 51950?",
                    "Have you checked flow in the generator power-supply branch, resolved the cause, "
                    "and verified that 51950 is the only fault on the panel?\n\n"
                    "The generator reset clears ALL pending faults. Yes sends one reset for this trip. "
                    "Power stays OFF at zero.",
                    icon="warning", default="no", parent=self):
                return
            confirmed_at = time.monotonic()

            def check_confirmation():
                if time.monotonic() - confirmed_at > 3 or current_trip() != review:
                    raise GeneratorReviewRequired("Cooling reset confirmation expired or the fault changed. Review again.")

            check_confirmation()
        except GeneratorReviewRequired as error:
            messagebox.showinfo("Cooling fault review", str(error), parent=self)
            return
        self._submit("generator", "reset reviewed cooling fault",
                     lambda runtime: runtime.reset_reviewed_cooling_fault(*review, check_confirmation=check_confirmation),
                     parameters={"reviewed_cooling_trip": review[0], "operator_confirmed_cooling": True})

    def _reset_generator_fault(self) -> None:
        """Error treatment → Reset generator fault: one confirmed reset, output stays OFF."""
        backend = self.events
        worker = self.workers.get("generator")

        def current_fault():
            if (not isinstance(backend, SessionBackend) or self.events is not backend or worker is None
                    or self.workers.get("generator") is not worker or self._closing or self._switching_session
                    or self._growth_locked or backend.regulation_active or self._translation_interlock
                    or "generator" not in self.writable_devices or not self.simulation and not self.controls_enabled):
                raise GeneratorReviewRequired("A fault reset requires an unlocked manual generator session.")
            event = backend.device_state("generator")
            if (event is None or event.kind != "reading" or event.monotonic_s is None
                    or not 0 <= time.monotonic() - event.monotonic_s <= 3):
                raise GeneratorReviewRequired("Waiting for fresh generator feedback. Check the connection.")
            sample = event.payload
            if not (sample.fault_count or sample.fault_number):
                raise GeneratorReviewRequired("The generator reports no fault. Nothing to reset.")
            if sample.remote_label != "RS232":
                raise GeneratorReviewRequired("A fault reset requires RS232 control.")
            if sample.operating_state.name != "OFF" or sample.switching_on:
                raise GeneratorReviewRequired("Output is ON. Use Output OFF, then reset the fault.")
            return sample.fault_count, sample.fault_function, sample.fault_number

        try:
            fault = current_fault()
            code = f"{fault[1]}{fault[2]:02d}"
            others = f" ({fault[0]} faults pending)" if fault[0] > 1 else ""
            if not messagebox.askyesno(
                    "Reset generator fault?",
                    f"The generator reports fault {code}{others}.\n\n"
                    "Yes sends one reset, like the reset key on the generator panel. "
                    "It clears ALL pending faults that the generator accepts. "
                    "A fault whose cause is still present stays.\n\n"
                    "Power stays OFF at zero. Afterwards use Enable output to continue.",
                    icon="warning", default="no", parent=self):
                return
            confirmed_at = time.monotonic()

            def check_confirmation():
                if time.monotonic() - confirmed_at > 5 or current_fault() != fault:
                    raise GeneratorReviewRequired("Reset confirmation expired or the fault changed. Choose Reset again.")

            check_confirmation()
        except GeneratorReviewRequired as error:
            messagebox.showinfo("Reset generator fault", str(error), parent=self)
            return
        self._submit("generator", "reset fault",
                     lambda runtime: runtime.reset_fault(check_confirmation=check_confirmation),
                     parameters={"fault": code, "fault_count": fault[0], "operator_requested_reset": True})

    def _enable_generator_output(self) -> None:
        backend = self.events
        last = backend.latest("generator") if isinstance(backend, SessionBackend) else None
        sample = last.payload if last is not None else None
        reviewed_trip = sample.cooling_trip_id if sample and sample.cooling_review_pending else None
        review = ("Previous 51950 · Power supply cooling flow.\n"
                  "Confirm that the cause has been resolved and cooling flow has been verified. "
                  "The previous ramp will stay cancelled.\n\n" if reviewed_trip is not None else "")
        if not self._confirm_physical(
            review + "Enable generator power output at ZERO setpoint? Cooling must be verified and faults resolved. "
            "This will select UDC only while output is OFF and the nominal setpoint is zero. RS232 control and RS232 setpoint source must be selected. "
            "After enabling, use Start ramp to increase power."):
            return
        def act(runtime):
            if (self.events is not backend or self._switching_session or self._closing or self._growth_locked
                    or "generator" not in self.writable_devices or not self.simulation and not self.controls_enabled
                    or isinstance(backend, SessionBackend) and backend.regulation_active):
                raise ValueError("Generator control ownership changed; output enable cancelled")
            # A trip during the dialog or in the queue needs its own review.
            if runtime.cooling_trip_id != (sample.cooling_trip_id if sample else 0):
                raise ValueError("New cooling fault since confirmation. Enable cancelled. Check the generator.")
            if sample and sample.cooling_review_required and reviewed_trip is None:
                raise ValueError("Cooling fault was active at confirmation. Verify cooling and review again.")
            return runtime.enable_output()
        self._submit("generator", "enable output", act,
                     parameters={"zero_setpoint_required":True, "reviewed_cooling_trip":reviewed_trip})

    def _disable_generator_output(self) -> None:
        self._submit("generator", "output off", lambda runtime: runtime.disable_output(),
                     parameters={"origin":"manual setup"})

    def _hold_ramp(self) -> None:
        if self._confirm_physical("Hold the working power request? UDC voltage feedback will continue."):
            self._submit("generator", "hold ramp", lambda runtime: runtime.cancel_ramp())

    def _tare(self) -> None:
        if self._confirm_physical("Tare the balance now?"):
            self._submit("balance", "tare", lambda balance: balance.tare())

    def _move_translation(self) -> None:
        try:
            target = self._decimal(self.translation_target, "Target position")
            speed = self._decimal(self.translation_speed, "Translation speed")
            if not Decimal("1") <= speed <= Decimal("120"):
                raise ValueError("Translation speed must be between 1 and 120 mm/min")
            minimum = self.connection_settings.minimum_position
            maximum = self.connection_settings.maximum_position
            if not minimum <= target <= maximum:
                raise ValueError(
                    f"Target must be between {minimum} and {maximum} mm"
                )
        except ValueError as error:
            messagebox.showerror("Invalid translation move", str(error))
            return
        if not self._confirm_physical(f"Move translation axis to {target} mm at {speed} mm/min?"):
            return
        self._submit(
            "translation", "absolute move",
            lambda axis: axis.move_to_mm(target, speed, profile=MotionProfile.SETUP),
            parameters={"target_mm":target,"speed_mm_per_min":speed},
        )

    def _begin_translation_jog(self, direction: int) -> None:
        if self._jog_active or self.translation_mode.get() != "manual":
            return
        button = self.jog_up_button if direction > 0 else self.jog_down_button
        if button.instate(["disabled"]):
            return
        try:
            speed = self._decimal(self.translation_speed, "Jog speed")
            if not Decimal("1") <= speed <= Decimal("120"):
                raise ValueError("Translation speed must be between 1 and 120 mm/min")
        except ValueError as error:
            messagebox.showerror("Invalid jog speed", str(error))
            return
        self._jog_active = True
        self._jog_direction = direction
        cancel = Event()
        self._jog_cancel = cancel
        boundary = (
            self.connection_settings.maximum_position
            if direction > 0
            else self.connection_settings.minimum_position
        )
        # Moving toward the configured boundary lets the controller enforce the
        # endpoint even if the mouse-release event or GUI process is delayed.
        submitted = self._submit(
            "translation",
            "start upward jog" if direction > 0 else "start downward jog",
            lambda axis: None if cancel.is_set() else axis.move_to_mm(boundary, speed, profile=MotionProfile.SETUP),
        )
        if submitted is False:
            cancel.set()
            self._jog_active = False
            self._jog_direction = 0

    def _end_translation_jog(self) -> None:
        if getattr(self, "_jog_cancel", None) is not None:
            self._jog_cancel.set()
        if not self._jog_active:
            return
        self._jog_active = False
        self._jog_direction = 0
        self._submit("translation", "release jog", lambda axis: axis.stop())

    def _stop_translation(self) -> None:
        if self._step_running:
            self._cancel_step_run()
            return
        if self._jog_active:
            # The new always-visible Stop behaves like releasing a held arrow.
            self._end_translation_jog()
            return
        self._submit("translation", "stop", lambda axis: axis.stop())

    def _start_rotation(self) -> None:
        try:
            rpm_decimal = self._decimal(self.rotation_target, "Rotation speed")
            if rpm_decimal != rpm_decimal.to_integral_value():
                raise ValueError("Rotation speed must be a whole RPM value")
            rpm = int(rpm_decimal)
        except ValueError as error:
            messagebox.showerror("Invalid rotation speed", str(error))
            return
        if not self._confirm_physical(f"Enable rotation at {rpm:+d} RPM?"):
            return

        self._submit(
            "rotation",
            "set speed and enable",
            lambda motor: set_rotation_speed_and_readback(motor, rpm),
            parameters={"requested_rpm":rpm},
        )

    def _stop_rotation(self) -> None:
        if self._confirm_physical("Safely stop and disable rotation?"):
            self._submit("rotation", "safe stop", lambda motor: motor.safe_stop())

    def _log(self, message: str, *, error: bool = False) -> None:
        if isinstance(getattr(self,"events",None),SessionBackend):
            self.events.put(DeviceEvent.now("operator","log",{"message":message,"error":error}))
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{timestamp}  {message}\n", "error" if error else "normal")
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("normal", foreground=MUTED)
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 250:
            self.log_text.delete("1.0", f"{lines - 200}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _refresh_generator_header(self) -> None:
        # Use the session's acquisition time even when Manual setup is hidden.
        if not isinstance(self.events, SessionBackend):
            return
        from .generator_controls import generator_summary
        state = self.events.device_state("generator")
        last = self.events.latest("generator")
        label, color, can_enable = generator_summary(
            last, state, time.monotonic(), configured="generator" in self.workers,
            display_failed="generator" in self._display_failed)
        if hasattr(self, "generator_header"):
            self.generator_header.configure(text=label, foreground=color)
        if can_enable != self._generator_enable_ready:
            self._generator_enable_ready = can_enable
            self._refresh_control_gates()
        if (state and state.kind == "reading" and last and
                (last.monotonic_s is None or not 0 <= time.monotonic()-last.monotonic_s <= 3)):
            self._set_status("generator", "STALE", RED)

    def _update_clock(self) -> None:
        if self._closing:
            return
        elapsed = int(time.monotonic() - self.started_at)
        days, remainder = divmod(elapsed, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        prefix = f"Day {days} · " if days else ""
        self.clock_var.set(f"{datetime.now():%d %b %Y · %H:%M:%S}   |   {prefix}{hours:02}:{minutes:02}:{seconds:02}")
        try:
            self._refresh_generator_header()
            self._refresh_recording_status()
        finally:
            if not self._closing:
                self.after(1000, self._update_clock)

    def _on_close(self) -> None:
        if self._closing:
            return
        dialog=getattr(self,"_trial_dialog",None)
        if dialog is not None and dialog.winfo_exists() and dialog._busy:
            messagebox.showinfo("Saving trial record","Wait for the trial record to finish saving before exiting.",parent=self)
            return
        active=getattr(self,"_growth_locked",False)
        if not messagebox.askyesno("Exit CZ Control?",
            ("A demo growth session is active. Exit and end the demo?\n\n" if active else "Exit CZ Control?\n\n")+
            "Monitoring will stop. Connected device workers will shut down and physical recordings will be flushed. "
            "Temporary demo data will be removed.",parent=self,icon="warning"):
            return
        self._closing = True
        self._limit_cancel.set()
        if self._step_permit is not None:
            self._step_permit.cancelled.set()
        self._discovery_cancel.set()
        self._session_connect_cancel.set()
        self._end_translation_jog()
        self._stop_calibration_jog()
        self._shutdown_done=Event()
        def stop():
            for worker in self.workers.values():worker.stop(timeout_seconds=3.)
            # Keep the recorder alive until all device shutdown events arrive.
            while any(worker.running for worker in self.workers.values()):
                for worker in self.workers.values():
                    if worker.running:worker.stop(timeout_seconds=1.)
            if isinstance(self.events,SessionBackend):self.events.close()
            self._shutdown_done.set()
        Thread(target=stop,name="cz-shutdown",daemon=True).start()
        self._await_shutdown()

    def _await_shutdown(self):
        if not self._shutdown_done.is_set():
            self.recording_var.set("Closing / flushing…")
            self.after(100,self._await_shutdown)
            return
        ControlDashboard._report_shutdown_results(self)
        self.destroy()
