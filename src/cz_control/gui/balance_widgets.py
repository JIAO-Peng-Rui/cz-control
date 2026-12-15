"""A mechanical-scale-style view of actual balance readings."""

from decimal import Decimal, ROUND_FLOOR
import math
import tkinter as tk
from tkinter import font as tkfont

from .typography import DIAL_FONT, SMALL_FONT
from .theme import BORDER, PANEL, MUTED, TEXT, TEAL, AMBER


DIAL_TICK = Decimal("0.02")


def dial_labels(ticks, *, cx, cy, radius, measure, line_height, width, bottom):
    """Keep the label nearest the pointer; omit neighbors that would overlap.

    This preserves readable large labels even at untared, multi-digit weights.
    Tick spacing and the underlying measured value are unchanged.
    """
    placed, boxes = [], []
    for angle, label, _major in sorted(ticks, key=lambda tick: abs(tick[0] + math.pi / 2)):
        if label is None:
            continue
        label = label.replace("-", "−")  # Full-width mathematical minus.
        distance = max(20, radius - 49)
        x, y = cx + distance * math.cos(angle), cy + distance * math.sin(angle)
        half = measure(label) / 2
        box = (x - half - 4, y - line_height / 2 - 3, x + half + 4, y + line_height / 2 + 3)
        if box[0] < 2 or box[2] > width - 2 or box[3] > bottom:
            continue
        if any(box[0] < other[2] and box[2] > other[0] and box[1] < other[3] and box[3] > other[1]
               for other in boxes):
            continue
        placed.append((x, y, label))
        boxes.append(box)
    return tuple(placed)


def dial_ticks(value: Decimal) -> tuple[tuple[float, str | None, bool], ...]:
    """Angle/label/major for a moving plate under a fixed vertical pointer.

    A 1-unit window spans 160 degrees. Values stay in the instrument's reported
    unit, and this display never invents changes between received samples.
    """
    if not value.is_finite():
        return ()
    origin = int((value / DIAL_TICK).to_integral_value(rounding=ROUND_FLOOR))
    result = []
    for tick in range(origin - 26, origin + 27):
        number = Decimal(tick) * DIAL_TICK
        offset = number - value
        if abs(offset) > Decimal("0.5"):
            continue
        angle = -math.pi / 2 + float(offset) * math.radians(160)
        major = tick % 5 == 0
        # Label every 0.2 unit, leaving readable space between the numbers.
        label = f"{number:.1f}" if tick % 10 == 0 else None
        result.append((angle, label, major))
    return tuple(result)


class BalanceDial(tk.Canvas):
    def __init__(self, parent: tk.Misc, *, background: str) -> None:
        super().__init__(parent, width=320, height=170, background=background,
                         highlightthickness=0, bd=0)
        self.value: Decimal | None = None
        self.unit = "g"
        self.stable = self.live = False
        self._label_font = tkfont.Font(self, font=DIAL_FONT)
        self.bind("<Configure>", lambda _event: self.redraw())

    def set_reading(self, value: Decimal, unit: str, stable: bool) -> None:
        self.value, self.unit, self.stable, self.live = value, unit, stable, True
        self.redraw()

    def clear(self) -> None:
        self.value, self.live = None, False
        self.redraw()

    def mark_stale(self) -> None:
        self.live = False
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:
            return
        if self.value is None or not self.value.is_finite():
            self.create_text(width / 2, height / 2, text="Waiting for balance…",
                             fill=MUTED, font=SMALL_FONT)
            return
        radius = min(width / 2 - 28, height * 0.78)
        cx, cy = width / 2, radius + 20
        self.create_oval(cx - radius, cy - radius, cx + radius, cy + radius,
                         fill=PANEL, outline=BORDER, width=2)
        ticks = dial_ticks(self.value)
        for angle, _label, major in ticks:
            outer, inner = radius - 9, radius - (24 if major else 17)
            self.create_line(
                cx + outer * math.cos(angle), cy + outer * math.sin(angle),
                cx + inner * math.cos(angle), cy + inner * math.sin(angle),
                fill=MUTED if major else BORDER, width=2 if major else 1,
            )
        for x, y, label in dial_labels(ticks, cx=cx, cy=cy, radius=radius,
                measure=self._label_font.measure, line_height=self._label_font.metrics("linespace"),
                width=width, bottom=height - 32):
            self.create_text(x, y, text=label, fill=TEXT, font=DIAL_FONT)
        # The plate/ticks move; the pointer stays above the centre of the scale.
        color = TEAL if self.live and self.stable else AMBER if self.live else MUTED
        self.create_polygon(cx - 8, 6, cx + 8, 6, cx, 27, fill=color, outline="")
        # Cover the lower part like the viewing window in an analogue body scale.
        self.create_rectangle(0, height - 31, width, height,
                              fill=self.cget("background"), outline="")
        label = f"{DIAL_TICK} {self.unit} / tick"
        if not self.live:
            label = "Last reading · " + label
        self.create_text(width / 2, height - 14, text=label, fill=MUTED, font=SMALL_FONT)
