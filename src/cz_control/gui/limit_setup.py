"""Operator commissioning UI. Hardware access stays in the existing worker."""

import tkinter as tk
from tkinter import messagebox, ttk

from cz_control.devices.translation.limit_safety import LimitStatus, profile_path
from .scrollable import ScrollablePanel
from .theme import PANEL, GREEN, RED, AMBER
from .typography import HEADING_FONT, SMALL_FONT


class LimitSetupDialog(tk.Toplevel):
    def __init__(self, parent, *, writable, on_action, on_close):
        super().__init__(parent)
        self.title("Translation safety setup")
        self.transient(parent)
        self.geometry(f"820x{min(670, self.winfo_screenheight() - 100)}")
        self.minsize(720, 540)
        self.configure(background=PANEL)
        self.protocol("WM_DELETE_WINDOW", on_close)
        self.on_action = on_action
        self.writable = writable
        self.status = None
        self.busy = False
        self.message = tk.StringVar(value="Reading physical controller; normal translation is locked until verified.")
        self.identity = tk.StringVar(value="Controller identity: waiting…")
        self.switches = tk.StringVar(value="Upper (IN2): unknown    Lower (IN3): unknown")
        self.tests = tk.StringVar(value="No commissioning tests recorded this session")
        panel = ScrollablePanel(self, width=790, height=700, background=PANEL)
        panel.pack(fill="both", expand=True)
        body = ttk.Frame(panel.content, style="Panel.TFrame", padding=20)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text="Translation hardware limits", style="Panel.TLabel", font=HEADING_FONT).grid(
            row=0, column=0, sticky="w", pady=(0, 10))
        ttk.Label(body, textvariable=self.identity, style="Panel.TLabel", wraplength=720).grid(row=1, sticky="w")
        self.state_label = ttk.Label(body, textvariable=self.message, style="Panel.TLabel", wraplength=720)
        self.state_label.grid(row=2, sticky="ew", pady=12)
        ttk.Label(body, textvariable=self.switches, style="Panel.TLabel").grid(row=3, sticky="w", pady=5)
        ttk.Label(body, style="Panel.TLabel", wraplength=720, text=
                  "Upper physical switch → Input 2 → native negative limit\n"
                  "Lower physical switch → Input 3 → native positive limit\n"
                  "Polarity: 1 for both; LM=1: directional stop with deceleration.\n"
                  "Input 4 and the zero reference are not changed. Calibration never disables these limits.").grid(
            row=4, sticky="w", pady=8)
        self.buttons = {}
        self._button(body, 5, "refresh_limits", "Read / verify current settings")
        self._button(body, 6, "restore_agreed_setup", "Restore agreed settings…")
        self._button(body, 7, "cancel_limit_test", "Stop / cancel test")
        self.recovery_frame = ttk.Frame(body, style="Panel.TFrame")
        self.recovery_frame.grid(row=8, sticky="ew", pady=(8, 0))
        self._button(self.recovery_frame, 0, "recover_up", "Recover upward 0.2 mm…", "recover_from_limit", 1)
        self._button(self.recovery_frame, 1, "recover_down", "Recover downward 0.2 mm…", "recover_from_limit", -1)
        self._button(self.recovery_frame, 2, "acknowledge_limits", "Acknowledge after release / retreat…")
        self.record = tk.StringVar(value="Agreed settings load automatically on physical connection.")
        ttk.Label(body, textvariable=self.record, style="Panel.TLabel", font=SMALL_FONT, wraplength=720).grid(
            row=9, sticky="w", pady=10)
        self.advanced_toggle = ttk.Button(body, text="Show optional commissioning checks", command=self._toggle_advanced)
        self.advanced_toggle.grid(row=10, sticky="w", pady=(4, 8))
        self.advanced = ttk.Frame(body, style="Panel.TFrame")
        self.advanced.grid(row=11, sticky="ew")
        self.advanced_visible = False
        self._button(self.advanced, 0, "configure_limits", "Begin optional commissioning…")
        ttk.Label(self.advanced, style="Panel.TLabel", wraplength=720, text=
                  "Optional signal checks: keep the motor stationary. Start one test, hold its safely accessible "
                  "switch for 3 seconds, then release. Test upper and lower separately. Starting commissioning "
                  "locks normal translation until the tests are saved or the agreed setup is restored.").grid(
            row=1, sticky="w", pady=(12, 6))
        tests = ttk.Frame(self.advanced, style="Panel.TFrame")
        tests.grid(row=2, sticky="ew")
        self._button(tests, 0, "signal_upper", "Test upper signal", "begin_limit_test", "upper")
        self._button(tests, 1, "signal_lower", "Test lower signal", "begin_limit_test", "lower")
        ttk.Label(self.advanced, style="Panel.TLabel", wraplength=720, text=
                  "Optional stopping checks: provide clear travel and an independent stop. Each test moves at "
                  "1 mm/min, bounded to 0.2 mm with a 5 s monitoring timeout. Wait for motion feedback, safely "
                  "actuate the matching switch, and hold it until the test passes. These checks do not measure "
                  "full-speed stopping clearance.").grid(row=3, sticky="w", pady=(12, 6))
        stops = ttk.Frame(self.advanced, style="Panel.TFrame")
        stops.grid(row=4, sticky="ew")
        self._button(stops, 0, "motion_upper", "Test upward stop…", "begin_limit_test", "upper", motion=True)
        self._button(stops, 1, "motion_lower", "Test downward stop…", "begin_limit_test", "lower", motion=True)
        ttk.Label(self.advanced, textvariable=self.tests, style="Panel.TLabel", wraplength=720).grid(
            row=5, sticky="w", pady=10)
        self._button(self.advanced, 6, "save_limit_setup", "Save tested setup in motor + local profile…")
        ttk.Label(self.advanced, style="Panel.TLabel", font=SMALL_FONT, wraplength=720, text=
                  "Saving tested setup sends motor command S, which stores ALL current working parameters. "
                  "Normal startup loads working IS/LM settings without sending S. Reconnect after a controlled "
                  "power cycle to check persistence; the application never power-cycles the motor.").grid(
            row=7, sticky="w", pady=10)
        self.advanced.grid_remove()
        ttk.Label(body, style="Panel.TLabel", font=SMALL_FONT, wraplength=720, text=
                  f"Local profile: {profile_path()}\n"
                  "The agreed setup is accepted for normal use; repeated switch tests are optional. "
                  "Controller settings are checked on connection and before motion. Restore is for lost settings. "
                  "A readback check does not establish physical switch operation.").grid(row=12, sticky="w", pady=12)
        ttk.Button(body, text="Close", command=on_close).grid(row=13, sticky="e")
        self.update_status(None)

    def _button(self, parent, row, key, label, action=None, *args, **kwargs):
        self.buttons[key] = ttk.Button(parent, text=label,
                                       command=lambda: self._action(action or key, args, kwargs))
        self.buttons[key].grid(row=row, column=0, sticky="ew", pady=4)

    def _toggle_advanced(self):
        self.advanced_visible = not self.advanced_visible
        self.advanced.grid() if self.advanced_visible else self.advanced.grid_remove()
        self.advanced_toggle.configure(text="Hide optional commissioning checks" if self.advanced_visible else
                                       "Show optional commissioning checks")

    def _action(self, name, args, kwargs):
        confirmations = {
            "restore_agreed_setup": "Restore the agreed upper/lower switch setup on this controller?\n\n"
                                    "IS=2,3,1; IS=3,2,1; LM=1. The axis must be stationary and both switches released. "
                                    "The local profile is saved as operator-accepted; no stopping tests are claimed. "
                                    "No motion, zero change, or motor-wide nonvolatile save is requested.",
            "configure_limits": "Apply IS=2,3,1; IS=3,2,1; LM=1 to this physical motor?\n\n"
                                "Normal motion stays locked until both signal and stopping tests pass and the profile is saved.",
            "save_limit_setup": "Save the verified limit setup in the motor and on this computer?\n\n"
                                "Motor command S saves ALL current working parameters, not only the limit assignments. "
                                "The motor must be stationary. No power cycle or motion will be commanded.",
            "acknowledge_limits": "Acknowledge the recorded fault and clear controller ER?\n\n"
                                  "Both switches must be released and motion stopped. Interrupted moves will not resume.",
            "recover_from_limit": "Request one 0.2 mm move away from the reached limit at 1 mm/min?\n\n"
                                  "Recovery can cross software bounds; physical limit protection remains enabled. "
                                  "An explicit limit-error acknowledgement is included. Supervise the move.",
        }
        if name == "begin_limit_test" and kwargs.get("motion"):
            direction = "upward" if args[0] == "upper" else "downward"
            question = (f"Begin a supervised {direction} stopping test now?\n\n"
                        "The motor will move at 1 mm/min, by at most 0.2 mm. Keep the mechanism clear. "
                        "Wait for motion feedback, then safely actuate the matching switch and hold it. "
                        "A host stop or timeout does not count as a passed controller stopping test.")
        else:
            question = confirmations.get(name)
        if question and not messagebox.askyesno("Confirm translation safety action", question,
                                               parent=self, icon="warning"):
            return
        self.on_action(name, args, kwargs)

    def set_busy(self, busy):
        self.busy = busy
        self.update_status(self.status)

    def set_error(self, error):
        self.busy = False
        self.update_status(self.status)
        self.message.set(str(error))
        self.state_label.configure(foreground=RED)

    def update_status(self, status: LimitStatus | None):
        self.status = status
        if status:
            config = status.configuration
            if config:
                self.identity.set(f"{config.part} · serial {config.serial} · {config.firmware}\n"
                                  f"Actual inputs: {config.inputs} · LM={config.mode} · AS={config.axis_mode}")
            self.message.set(("Configuration verified against saved profile. " if status.ready else "")
                             + status.reason + ("\n" + status.test if status.test else ""))
            self.state_label.configure(foreground=GREEN if status.ready else RED if status.latched else AMBER)
            self.switches.set(f"Upper (IN2): {'PRESSED' if status.upper else 'released'}    "
                              f"Lower (IN3): {'PRESSED' if status.lower else 'released'}")
            self.tests.set(f"Signal tests this setup: {', '.join(status.stationary_tests) or 'none'}\n"
                           f"Controller stopping tests: {', '.join(status.stopping_tests) or 'none'}\n"
                           f"Saved setup record: {status.saved_at or 'not saved'}")
            self.record.set(("Operator-accepted setup; no physical stopping tests recorded."
                             if status.profile_basis == "operator_accepted" else
                             "Commissioned setup with recorded signal and stopping tests."
                             if status.profile_basis == "tested" else "No accepted setup saved yet.")
                            + (f"\nSaved: {status.saved_at}" if status.saved_at else ""))
            self.recovery_frame.grid() if status.latched else self.recovery_frame.grid_remove()
        else:
            self.recovery_frame.grid_remove()
        for key, button in self.buttons.items():
            enabled = not self.busy and (key == "refresh_limits" or self.writable)
            if key != "refresh_limits" and status is None:
                enabled = False
            if key.startswith(("signal_", "motion_")):
                enabled = enabled and status.configured and not status.ready and not status.latched and not status.test
            if key.startswith("motion_"):
                enabled = enabled and set(status.stationary_tests) == {"upper", "lower"}
            if key == "restore_agreed_setup":
                enabled = enabled and not status.latched and not status.test and not status.upper and not status.lower
            if key == "save_limit_setup":
                enabled = (enabled and status.configured and not status.ready and not status.latched and not status.test
                           and set(status.stopping_tests) == {"upper", "lower"}
                           and set(status.stationary_tests) == {"upper", "lower"})
            if key.startswith("recover_"):
                enabled = (enabled and status.configured and status.latched and not status.test
                           and not (status.upper and status.lower)
                           and status.fault_code == (83 if key == "recover_up" else 84))
            if key == "acknowledge_limits":
                enabled = enabled and status.latched and not status.upper and not status.lower and not status.test
            if key == "cancel_limit_test":
                enabled = self.writable  # Stop remains available during queued actions.
            button.state(["!disabled"] if enabled else ["disabled"])
