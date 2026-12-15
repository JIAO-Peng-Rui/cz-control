"""Read-only position ruler for the translation card."""

from decimal import Decimal
import tkinter as tk

from .typography import RULER_FONT, SMALL_FONT

def ruler_position_fraction(
    position: Decimal | None,
    minimum: Decimal | None,
    maximum: Decimal | None,
) -> float | None:
    """Return distance down the ruler: upper limit=0, lower limit=1.

    Out-of-range readings stay at the nearest end; the widget separately
    colours them red and displays their actual value.
    """
    if any(value is None or not value.is_finite() for value in (position, minimum, maximum)):
        return None
    if minimum >= maximum:
        return None
    fraction = (maximum - position) / (maximum - minimum)
    return float(max(Decimal(0), min(Decimal(1), fraction)))


def _limit_label(value: Decimal) -> str:
    return f"{value:+.3f}".rstrip("0").rstrip(".").replace("-", "−") + " mm"


class TranslationRuler(tk.Canvas):
    """A position indicator only; clicking it never commands movement."""

    def __init__(self, parent: tk.Misc, *, background: str) -> None:
        super().__init__(
            parent, width=174, height=264, background=background,
            highlightthickness=0, bd=0,
        )
        self.position: Decimal | None = None
        self.minimum: Decimal | None = None
        self.maximum: Decimal | None = None
        self.live = False
        self.bind("<Configure>", lambda _event: self.redraw())

    def set_reading(
        self,
        position: Decimal | None,
        minimum: Decimal | None,
        maximum: Decimal | None,
        *,
        live: bool = True,
    ) -> None:
        self.position, self.minimum, self.maximum = position, minimum, maximum
        self.live = live and position is not None
        self.redraw()

    def mark_stale(self) -> None:
        self.live = False
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        width = self.winfo_width()
        height = self.winfo_height()
        if width <= 1:
            width = int(self.cget("width"))
        if height <= 1:
            height = int(self.cget("height"))
        top, bottom, axis = 34, height - 34, 25
        muted, border = "#526279", "#d6e0eb"
        limits_known = (
            self.minimum is not None and self.maximum is not None
            and self.minimum.is_finite() and self.maximum.is_finite()
            and self.minimum < self.maximum
        )
        if not limits_known:
            self.create_text(
                width / 2, height / 2, text="Limits\nunavailable", fill=muted,
                font=SMALL_FONT, justify="center",
            )
            return
        self.create_text(
            width / 2, 13, text=_limit_label(self.maximum), fill=muted,
            font=RULER_FONT,
        )
        self.create_text(
            width / 2, height - 13, text=_limit_label(self.minimum), fill=muted,
            font=RULER_FONT,
        )
        self.create_line(axis, top, axis, bottom, fill=border, width=3)
        for tick in range(21):
            y = top + (bottom - top) * tick / 20
            major = tick % 5 == 0
            self.create_line(axis - (8 if major else 4), y, axis + (8 if major else 4), y,
                             fill=muted if major else border)
            if major and tick not in (0, 20):
                value = self.maximum - (self.maximum - self.minimum) * Decimal(tick) / 20
                self.create_text(
                    axis + 16, y, text=f"{value:+.3g}".replace("-", "−"), anchor="w", fill=muted,
                    font=RULER_FONT,
                )
        fraction = ruler_position_fraction(self.position, self.minimum, self.maximum)
        if fraction is None:
            self.create_text(
                width - 5, (top + bottom) / 2, text="Waiting…", anchor="e", fill=muted,
                font=SMALL_FONT,
            )
            return
        outside = self.position < self.minimum or self.position > self.maximum
        color = "#d94b5b" if outside else "#087f76" if self.live else muted
        y = top + fraction * (bottom - top)
        # Horizontal marker and its label float with the measured position.
        self.create_rectangle(8, y - 3, 49, y + 3, fill=color, outline="")
        self.create_polygon(2, y, 9, y - 6, 9, y + 6, fill=color, outline="")
        self.create_rectangle(52, y - 12, width, y + 12,
                              fill=self.cget("background"), outline="")
        self.create_text(
            width - 3, y, text=f"{self.position:+.2f}".replace("-", "−"), anchor="e", fill=color,
            font=RULER_FONT,
        )
        if outside:
            # Point outside the permitted span instead of implying an in-range reading.
            direction = -1 if self.position > self.maximum else 1
            self.create_polygon(
                axis, y + direction * 9, axis - 5, y + direction * 3,
                axis + 5, y + direction * 3, fill=color, outline="",
            )
