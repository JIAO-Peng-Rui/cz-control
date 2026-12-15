from decimal import Decimal
from types import SimpleNamespace

import pytest

from cz_control.gui import app as app_module
from cz_control.gui.app import ConnectionSettings, ControlDashboard
from cz_control.gui.runtime import BalanceSnapshot, TranslationSnapshot
from cz_control.gui.translation_widgets import TranslationRuler, ruler_position_fraction
from cz_control.devices.translation import ReferenceUpdate
from cz_control.gui.runtime import DeviceEvent
from cz_control.gui.step_insertion import StepProgress, build_step_plan


@pytest.mark.parametrize("position, expected", [
    ("20", 0.0), ("-300", 1.0), ("-140", 0.5), ("0", 0.0625),
    ("30", 0.0), ("-310", 1.0),
])
def test_ruler_increases_upward_and_keeps_marker_on_the_scale(position, expected):
    assert ruler_position_fraction(Decimal(position), Decimal("-300"), Decimal("20")) == expected


@pytest.mark.parametrize("position, minimum, maximum", [
    (None, Decimal("-300"), Decimal("20")),
    (Decimal(0), None, None),
    (Decimal(0), Decimal(10), Decimal(10)),
    (Decimal(0), Decimal(20), Decimal(-300)),
    (Decimal("NaN"), Decimal(-300), Decimal(20)),
])
def test_ruler_does_not_fabricate_positions_when_data_or_limits_are_missing(position, minimum, maximum):
    assert ruler_position_fraction(position, minimum, maximum) is None


def test_rebased_reference_preserves_physical_marker_location():
    before = ruler_position_fraction(Decimal(-100), Decimal(-300), Decimal(20))
    after = ruler_position_fraction(Decimal(0), Decimal(-200), Decimal(120))
    assert before == after


class Value:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Widget:
    """Capture layout requests/events while avoiding a native display."""

    def __init__(self, parent=None, **options):
        self.options = options
        self.children = []
        self.visible = True
        self.flags = set()
        self.bindings = {}
        self.propagate = True
        if parent is not None:
            parent.children.append(self)

    def grid(self, **options):
        self.visible = True
        self.grid_options = options

    def grid_remove(self):
        self.visible = False

    def grid_propagate(self, enabled):
        self.propagate = enabled

    def columnconfigure(self, *args, **kwargs):
        pass

    def rowconfigure(self, *args, **kwargs):
        pass

    def place(self, **kwargs):
        pass

    def pack(self, **kwargs):
        pass

    def bind(self, event, callback):
        self.bindings[event] = callback

    def configure(self, **options):
        self.options.update(options)

    def winfo_exists(self):
        return True

    def state(self, flags):
        for flag in flags:
            if flag.startswith("!"):
                self.flags.discard(flag[1:])
            else:
                self.flags.add(flag)

    def instate(self, flags):
        return all(flag in self.flags for flag in flags)

    def get(self):
        return self.options["textvariable"].get()

    def set(self, *args):
        self.last_set = args

    def set_reading(self, *args, **kwargs):
        self.last_reading = args, kwargs


def build_translation_card(monkeypatch):
    for kind in ("Frame", "Label", "Button", "Entry", "Radiobutton"):
        monkeypatch.setattr(app_module.ttk, kind, Widget)
    monkeypatch.setattr(app_module.tk, "StringVar", Value)
    monkeypatch.setattr(app_module, "RoundedBadge", Widget)
    monkeypatch.setattr(app_module, "TranslationRuler", Widget)
    app = SimpleNamespace(
        connection_settings=ConnectionSettings(),
        simulation=True, _physical_translation_limits=(Decimal(-300), Decimal(20)),
        translation_speed_value=Value("100"), translation_target_value=Value("0"),
        _translation_auto_initialized=False,
        _translation_last_mode="manual", step_speed_value=Value("1"),
        _step_running=False, _step_start_pending=False, _step_dialog=None,
        _step_setup_id=0, _step_permit=None, _last_step_phase="idle",
        _latest={"translation": TranslationSnapshot(Decimal(-25), Decimal(0), 0)},
        _gated_buttons={}, _switching_session=False, _translation_interlock=False,
        workers={"translation": object()}, writable_devices={"translation"},
        _jog_active=False, _jog_direction=0, _jog_cancel=None, commands=[], timers=[], cancelled=[],
    )
    app._card = lambda *args: Widget()
    app._gate = lambda button, device: ControlDashboard._gate(app, button, device)
    app._refresh_control_gates = lambda: ControlDashboard._refresh_control_gates(app)
    app._apply_translation_mode = lambda: ControlDashboard._apply_translation_mode(app)
    app._translation_mode_changed = lambda: ControlDashboard._translation_mode_changed(app)
    app._update_translation_speed_indicator = lambda: ControlDashboard._update_translation_speed_indicator(app)
    app._begin_translation_jog = lambda direction: ControlDashboard._begin_translation_jog(app, direction)
    app._end_translation_jog = lambda: ControlDashboard._end_translation_jog(app)
    app._move_translation = lambda: None
    app._translation_action = lambda: ControlDashboard._translation_action(app)
    app._cancel_step_run = lambda: ControlDashboard._cancel_step_run(app)
    app._stop_translation = lambda: ControlDashboard._stop_translation(app)
    app._confirm_physical = lambda _text: True
    app._decimal = ControlDashboard._decimal
    app._submit = lambda device, label, action: app.commands.append((device, label, action))
    app.after = lambda delay, callback: app.timers.append((delay, callback)) or "watchdog"
    app.after_cancel = app.cancelled.append
    ControlDashboard._build_translation_card(app, Widget(), 1, 0)
    return app


def test_switching_mode_keeps_widgets_geometry_and_entered_values(monkeypatch):
    app = build_translation_card(monkeypatch)
    body = app.translation_controls
    geometry = body.options.copy()
    children = tuple(body.children)
    speed_entry, ruler = app.translation_speed, app.translation_ruler
    app.translation_speed_value.set("42")

    app.translation_mode.set("auto")
    app._translation_mode_changed()
    assert app.translation_target_value.get() == "-25"
    app.translation_target_value.set("-80")
    app.translation_mode.set("manual")
    app._translation_mode_changed()
    app.translation_mode.set("auto")
    app._translation_mode_changed()

    assert app.translation_controls is body
    assert body.options == geometry
    assert body.propagate is False
    assert tuple(body.children) == children
    assert app.translation_speed is speed_entry
    assert app.translation_ruler is ruler
    assert app.translation_speed_value.get() == "42"
    assert app.translation_target_value.get() == "-80"


def test_arrows_are_manual_only_and_respect_existing_interlocks(monkeypatch):
    app = build_translation_card(monkeypatch)
    assert not app.jog_up_button.instate(["disabled"])
    assert not app.jog_down_button.instate(["disabled"])
    assert app.move_button.instate(["disabled"])
    app.translation_mode.set("auto")
    app._translation_mode_changed()
    assert app.jog_up_button.instate(["disabled"])
    assert app.jog_down_button.instate(["disabled"])
    assert not app.move_button.instate(["disabled"])

    app._translation_interlock = True
    app._refresh_control_gates()
    assert all(button.instate(["disabled"]) for button in app._gated_buttons["translation"]
               if button is not app.translation_stop_button)
    assert not app.translation_stop_button.instate(["disabled"])
    app._translation_interlock = False
    app.writable_devices.clear()
    app._refresh_control_gates()
    assert all(button.instate(["disabled"]) for button in app._gated_buttons["translation"])


def test_growth_lock_disables_manual_stop_and_motion_then_restores_them(monkeypatch):
    app=build_translation_card(monkeypatch)
    app._growth_locked=True
    app._refresh_control_gates()
    assert all(button.instate(["disabled"]) for button in app._gated_buttons["translation"])
    assert app.translation_stop_button.instate(["disabled"])
    app._growth_locked=False
    app._refresh_control_gates()
    assert not app.translation_stop_button.instate(["disabled"])


def test_physical_motion_needs_verified_hardware_profile_but_stop_stays_available(monkeypatch):
    from cz_control.devices.translation.limit_safety import LimitStatus
    app = build_translation_card(monkeypatch)
    app.simulation = False
    app._hardware_limit_status = None
    app._refresh_control_gates()
    assert app.jog_up_button.instate(["disabled"])
    assert not app.translation_stop_button.instate(["disabled"])
    app._hardware_limit_status = LimitStatus(configured=True, ready=True)
    app._refresh_control_gates()
    assert not app.jog_up_button.instate(["disabled"])
    app._limit_dialog = object()
    app._refresh_control_gates()
    assert app.jog_up_button.instate(["disabled"])
    app._limit_dialog = None
    app._hardware_limit_status = LimitStatus(configured=True, latched=True)
    app._refresh_control_gates()
    assert app.jog_up_button.instate(["disabled"])
    assert not app.translation_stop_button.instate(["disabled"])


def test_dismissed_safety_dialog_cancels_queued_write_before_execution():
    from threading import Event
    queued = []
    app = SimpleNamespace(
        _limit_dialog=SimpleNamespace(set_busy=lambda _: None), _limit_cancel=Event(),
        _submit=lambda _device, _label, action: queued.append(action) or True,
    )
    ControlDashboard._limit_action(app, "save_limit_setup", (), {})
    app._limit_cancel.set()
    writes = []
    with pytest.raises(ValueError, match="cancelled"):
        queued[0](SimpleNamespace(safety_action=lambda *a, **kw: writes.append(a)))
    assert writes == []


def test_mode_change_stops_held_jog_before_showing_auto(monkeypatch):
    app = build_translation_card(monkeypatch)
    app.jog_up_button.bindings["<ButtonPress-1>"](None)
    assert app._jog_active
    app.translation_mode.set("auto")
    app._translation_mode_changed()

    assert [command[1] for command in app.commands] == ["start upward jog", "release jog"]
    assert app._jog_cancel.is_set()
    assert not app._jog_active


def test_release_or_leaving_arrow_stops_only_once(monkeypatch):
    app = build_translation_card(monkeypatch)
    button = app.jog_down_button
    button.bindings["<ButtonPress-1>"](None)
    button.bindings["<Leave>"](None)
    button.bindings["<ButtonRelease-1>"](None)

    assert [command[1] for command in app.commands] == ["start downward jog", "release jog"]


def test_stop_button_cancels_manual_hold_without_scheduling_a_duration_limit(monkeypatch):
    app = build_translation_card(monkeypatch)
    app.jog_up_button.bindings["<ButtonPress-1>"](None)
    app._stop_translation()

    assert app.timers == []
    assert app._jog_cancel.is_set()
    assert app.commands[-1][1] == "release jog"
    assert not app._jog_active


def test_released_manual_hold_cannot_start_motion_later_from_the_queue(monkeypatch):
    app = build_translation_card(monkeypatch)
    app._begin_translation_jog(-1)
    app._end_translation_jog()
    axis = SimpleNamespace(move_to_mm=lambda *args, **kw: pytest.fail('released hold must not start'))
    app.commands[0][2](axis)
    assert app.timers == []


@pytest.mark.parametrize('side, blocked, away', [('lower', -1, 1), ('upper', 1, -1)])
def test_gui_blocks_only_reached_direction_and_release_does_not_restart_old_hold(monkeypatch, side, blocked, away):
    from cz_control.devices.translation.limit_safety import LimitStatus
    app = build_translation_card(monkeypatch)
    app.simulation = False
    app._hardware_limit_status = LimitStatus(configured=True, ready=True)
    app._limit_dialog = None
    app._last_limit_message = None
    app._set_status = lambda *args: None
    app._log = lambda *args, **kw: None
    app._refresh_control_gates()
    app._begin_translation_jog(blocked)
    status = LimitStatus(configured=True, ready=True, upper=side == 'upper', lower=side == 'lower',
                         trip_sequence=1, last_limit=side, reason=f'{side} limit')
    ControlDashboard._show_limit_status(app, status)
    blocked_button = app.jog_up_button if blocked > 0 else app.jog_down_button
    away_button = app.jog_up_button if away > 0 else app.jog_down_button
    assert blocked_button.instate(['disabled'])
    assert not away_button.instate(['disabled'])
    assert not app._jog_active and app._jog_cancel.is_set()
    app._begin_translation_jog(away)
    assert app._jog_active
    ControlDashboard._show_limit_status(app, status)
    assert app._jog_active  # Continuing away while still pressed is permitted.
    app._end_translation_jog()
    before = len(app.commands)
    ControlDashboard._show_limit_status(app, LimitStatus(configured=True, ready=True, trip_sequence=1, last_limit=side))
    assert not app.jog_up_button.instate(['disabled'])
    assert not app.jog_down_button.instate(['disabled'])
    assert len(app.commands) == before  # Release restores controls, not motion.


def test_ruler_uses_motor_reading_instead_of_auto_target(monkeypatch):
    app = build_translation_card(monkeypatch)
    app.started_at = 0
    app._calibration_position = Value()
    app.translation_mode.set("auto")
    app._translation_mode_changed()
    app.translation_target_value.set("-80")
    snapshot = TranslationSnapshot(Decimal("-32.5"), Decimal("-10"), 0)

    ControlDashboard._display_reading(app, "translation", snapshot)

    args, _kwargs = app.translation_ruler.last_reading
    assert args == (Decimal("-32.5"), Decimal("-300"), Decimal("20"))
    assert app.translation_target_value.get() == "-80"


def test_calibration_rebases_ruler_limits_and_target_to_new_reference(monkeypatch):
    app = build_translation_card(monkeypatch)
    app._calibration_position = Value()
    app._log = lambda *args, **kwargs: None
    saved = []
    monkeypatch.setattr(app_module, "save_translation_limits", lambda *args: saved.append(args))
    update = ReferenceUpdate(Decimal("-100"), Decimal("0"), Decimal("-200"), Decimal("120"))

    ControlDashboard._handle_event(app, DeviceEvent.now(
        "translation", "command", {"label": "set reference", "result": update},
    ))

    args, _kwargs = app.translation_ruler.last_reading
    assert args == (Decimal("0"), Decimal("-200"), Decimal("120"))
    assert app.translation_target_value.get() == "0"
    assert saved == []  # This fixture is Demo; never overwrite physical limits.
    assert app._physical_translation_limits == (Decimal(-300), Decimal(20))


def test_physical_calibration_saves_rebased_limits(monkeypatch):
    app = build_translation_card(monkeypatch)
    app.simulation = False
    app._calibration_position = Value()
    app._log = lambda *args, **kwargs: None
    saved = []
    monkeypatch.setattr(app_module, "save_translation_limits", lambda *args: saved.append(args))
    update = ReferenceUpdate(Decimal(-100), Decimal(0), Decimal(-200), Decimal(120))

    ControlDashboard._handle_event(app, DeviceEvent.now(
        "translation", "command", {"label": "set reference", "result": update},
    ))

    assert saved == [(Decimal(-200), Decimal(120))]
    assert app._physical_translation_limits == (Decimal(-200), Decimal(120))


def test_declining_step_mode_does_not_open_setup_or_move(monkeypatch):
    app = build_translation_card(monkeypatch)
    monkeypatch.setattr(app_module.messagebox, "askyesno", lambda *args, **kwargs: False)
    app._open_step_setup = lambda: pytest.fail("declined setup must not open")
    app.translation_mode.set("step")

    app._translation_mode_changed()

    assert app.translation_mode.get() == "manual"
    assert not app.commands


def test_selecting_step_prompts_setup_and_uses_separate_slow_default(monkeypatch):
    app = build_translation_card(monkeypatch)
    monkeypatch.setattr(app_module.messagebox, "askyesno", lambda *args, **kwargs: True)
    opened = []
    app._open_step_setup = lambda: opened.append(True)
    app.translation_mode.set("step")

    app._translation_mode_changed()

    assert opened == [True]
    assert not app.commands
    assert app.translation_speed.get() == "1"
    assert app.translation_speed.instate(["disabled"])
    assert app.jog_up_button.instate(["disabled"])
    assert app.move_button.options["text"] == "Setup…"


def test_active_step_allows_stop_but_blocks_modes_and_other_axis_commands(monkeypatch):
    app = build_translation_card(monkeypatch)
    app.translation_mode.set("step")
    app._step_running = True

    app._refresh_control_gates()

    assert app.jog_up_button.instate(["disabled"])
    assert app.jog_down_button.instate(["disabled"])
    assert app.move_button.instate(["disabled"])
    assert not app.translation_stop_button.instate(["disabled"])
    assert all(button.instate(["disabled"]) for button in app.translation_mode_buttons)


def test_old_idle_snapshot_cannot_unlock_a_pending_step_start(monkeypatch):
    app = build_translation_card(monkeypatch)
    app._step_running = app._step_start_pending = True

    ControlDashboard._show_step_progress(app, StepProgress(), stationary=True)

    assert app._step_running
    assert app._step_start_pending


@pytest.mark.parametrize("approved", [False, True])
def test_step_plan_needs_final_confirmation_and_stop_cancels_same_permit(monkeypatch, approved):
    app = build_translation_card(monkeypatch)
    app.translation_mode.set("step")
    app._step_dialog = SimpleNamespace(set_busy=lambda busy: None, destroy=lambda: None)
    app._close_step_setup = lambda: ControlDashboard._close_step_setup(app)
    app._submit = lambda device, label, action: app.commands.append((device, label, action)) or True
    monkeypatch.setattr(app_module.messagebox, "askyesno", lambda *args, **kwargs: approved)
    plan = build_step_plan(Decimal(0), Decimal(-25), Decimal(1), Decimal(-300), Decimal(20))

    ControlDashboard._confirm_step_plan(app, plan)

    if not approved:
        assert not app.commands
        assert app._step_permit is None
    else:
        assert app.commands[0][1] == "start step insertion"
        permit = app._step_permit
        received = []
        app.commands[0][2](SimpleNamespace(start_step=lambda *args: received.append(args)))
        assert received == [(plan, permit)]
        assert app._step_running and app._step_start_pending
        ControlDashboard._stop_translation(app)
        assert permit.cancelled.is_set()
        assert app.commands[-1][1] == "stop step insertion"


def test_balance_dial_follows_reading_and_tare_is_below_it(monkeypatch):
    for kind in ("Frame", "Label", "Button"):
        monkeypatch.setattr(app_module.ttk, kind, Widget)
    monkeypatch.setattr(app_module.tk, "StringVar", Value)
    monkeypatch.setattr(app_module, "BalanceDial", Widget)
    app = SimpleNamespace(
        _card=lambda *args: Widget(), _gate=lambda *args: None,
        _tare=lambda: None, started_at=0,
        _weight=SimpleNamespace(append=lambda *args: None),
        process_chart=SimpleNamespace(), _redraw_process_chart=lambda: None,
    )
    ControlDashboard._build_balance_card(app, Widget(), 0, 1)

    ControlDashboard._display_reading(app, "balance", BalanceSnapshot(Decimal("245.123"), "g", True))

    assert app.balance_dial.grid_options["row"] < app.tare_button.grid_options["row"]
    assert app.balance_dial.last_reading[0] == (Decimal("245.123"), "g", True)
    assert app.balance_metric.get() == "245.123 g"


def test_ruler_draws_out_of_range_reading_in_red_at_boundary():
    calls = []
    canvas = SimpleNamespace(
        position=Decimal(30), minimum=Decimal(-300), maximum=Decimal(20), live=True,
        delete=lambda *args: None, winfo_width=lambda: 132, winfo_height=lambda: 208,
        cget=lambda key: "#f8fafc",
    )
    for kind in ("text", "line", "rectangle", "polygon"):
        setattr(canvas, f"create_{kind}", lambda *args, kind=kind, **kwargs: calls.append((kind, args, kwargs)))

    TranslationRuler.redraw(canvas)

    assert any(kind == "text" and data.get("text") == "+30.00" and data["fill"] == "#d94b5b"
               for kind, _coords, data in calls)
    axis_top = next(coords[1] for kind, coords, _data in calls
                    if kind == "line" and coords[0] == coords[2])
    assert any(kind == "rectangle" and (coords[1] + coords[3]) / 2 == axis_top and data["fill"] == "#d94b5b"
               for kind, coords, data in calls)
