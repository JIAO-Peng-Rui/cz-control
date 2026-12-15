"""Configuration-only dialog for staged seed insertion; never accesses hardware."""

from decimal import Decimal, InvalidOperation
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from .step_insertion import STEP_DISTANCE_MM, STEP_DWELL_SECONDS, StepFeedback
from .typography import HEADING_FONT, METRIC_FONT, SMALL_FONT


class StepSetupDialog(tk.Toplevel):
    def __init__(
        self, parent: tk.Misc, minimum: Decimal, maximum: Decimal, *,
        speed: str, on_refresh: Callable[[], None],
        on_review: Callable[[Decimal, Decimal], None], on_cancel: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.title("Step · seed insertion")
        self.transient(parent)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", on_cancel)
        self._on_review = on_review
        self.minimum, self.maximum = minimum, maximum
        self.position = tk.StringVar(value="Loading current position…")
        self.target = tk.StringVar(value="")
        self.speed = tk.StringVar(value=speed)
        self.message = tk.StringVar(value="Reading the controller; no motion has been requested.")
        self._ready = False
        body = ttk.Frame(self, style="Panel.TFrame", padding=22)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text="Staged downward seed insertion", style="Panel.TLabel",
                  font=HEADING_FONT).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))
        ttk.Label(body, text="Current controller position", style="Panel.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w")
        ttk.Label(body, textvariable=self.position, style="Panel.TLabel", font=METRIC_FONT).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(4, 14))
        ttk.Label(body, text="Target position (mm)", style="Panel.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, 18))
        self.target_entry = ttk.Entry(body, textvariable=self.target, width=18)
        self.target_entry.grid(row=3, column=1, sticky="ew", pady=5)
        ttk.Label(body, text="Moving speed (mm/min)", style="Panel.TLabel").grid(
            row=4, column=0, sticky="w", padx=(0, 18))
        self.speed_entry = ttk.Entry(body, textvariable=self.speed, width=18)
        self.speed_entry.grid(row=4, column=1, sticky="ew", pady=5)
        ttk.Label(body, style="Panel.TLabel", font=SMALL_FONT, wraplength=560,
                  text=f"Downward only · up to {STEP_DISTANCE_MM} mm per move · "
                       f"{STEP_DWELL_SECONDS} s stationary pause between moves.\n"
                       f"Saved range: [{minimum}, {maximum}] mm. Speed: 1–120 mm/min.\n"
                       "The last move is shortened to reach the target. No extra pause follows the final move.").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(12, 10))
        ttk.Label(body, textvariable=self.message, style="Panel.TLabel", wraplength=560).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(0, 14))
        buttons = ttk.Frame(body, style="Panel.TFrame")
        buttons.grid(row=7, column=0, columnspan=2, sticky="ew")
        self.refresh_button = ttk.Button(buttons, text="Refresh position", command=on_refresh)
        self.refresh_button.grid(row=0, column=0, padx=(0, 8))
        ttk.Button(buttons, text="Cancel", command=on_cancel).grid(row=0, column=1, padx=(0, 8))
        self.review_button = ttk.Button(buttons, text="Review plan…", style="Accent.TButton",
                                        command=self._review)
        self.review_button.grid(row=0, column=2)
        self.set_busy(True)
        self.grab_set()

    def set_busy(self, busy: bool) -> None:
        for widget in (self.target_entry, self.speed_entry, self.refresh_button):
            widget.state(["disabled"] if busy else ["!disabled"])
        self.review_button.state(["!disabled"] if self._ready and not busy else ["disabled"])

    def set_feedback(self, feedback: StepFeedback) -> None:
        self.position.set(f"{feedback.position_mm:+.3f} mm")
        self._ready = (
            feedback.position_mm.is_finite() and feedback.velocity_mm_per_min.is_finite()
            and feedback.error_code == 0 and feedback.velocity_mm_per_min == 0
            and self.minimum <= feedback.position_mm <= self.maximum
        )
        if not self.target.get() and feedback.position_mm.is_finite():
            self.target.set(str(max(self.minimum, feedback.position_mm - STEP_DISTANCE_MM)))
        self.message.set(
            "Enter a lower target and a moving speed, then review the sequence."
            if self._ready else "Axis must be stationary, inside the saved range, and free of controller errors."
        )
        self.set_busy(False)
        self.target_entry.focus_set()

    def set_error(self, message: str) -> None:
        self.message.set(message)
        self._ready = False
        self.set_busy(False)

    def _review(self) -> None:
        try:
            target, speed = Decimal(self.target.get().strip()), Decimal(self.speed.get().strip())
            if not target.is_finite() or not speed.is_finite() or not Decimal(1) <= speed <= Decimal(120):
                raise ValueError("Use a finite target and a speed between 1 and 120 mm/min")
        except (InvalidOperation, ValueError) as error:
            messagebox.showerror("Invalid Step settings", str(error), parent=self)
            return
        self._on_review(target, speed)
