"""Regression checks for title/legend collisions at different canvas widths."""

import math
from types import SimpleNamespace

import pytest

from cz_control.gui.app import AxisRangeTracker, ControlDashboard, DualAxisTrendChart
from cz_control.gui.scrollable import ScrollablePanel


class Canvas:
    """Measure text consistently without depending on a desktop window server."""

    def __init__(self, width, height=650):
        self.width, self.height = width, height
        self.items = {}
        self.next_id = 0
        self.title = "Process trend"
        self.left_unit = "generator power (%)"
        self.right_unit = "balance weight (g)"
        self.left_series = (((0, 0.0), (1, 0.0)), ((0, 0.0), (1, 0.0)))
        self.right_series = (((0, 245.0), (1, 245.0)),)
        self.left_range = AxisRangeTracker(1.0, nonnegative=True)
        self.right_range = AxisRangeTracker(1.0)

    def _draw_header(self, width):
        return DualAxisTrendChart._draw_header(self, width)

    def winfo_width(self):
        return self.width

    def winfo_height(self):
        return self.height

    def create(self, kind, coords, options):
        self.next_id += 1
        self.items[self.next_id] = (kind, coords, options)
        return self.next_id

    def create_text(self, *coords, **options):
        return self.create("text", coords, options)

    def create_line(self, *coords, **options):
        return self.create("line", coords, options)

    def create_oval(self, *coords, **options):
        return self.create("oval", coords, options)

    def bbox(self, item):
        kind, coords, options = self.items[item]
        assert kind == "text"
        x, y = coords
        size = options["font"][1]
        text_width = len(options["text"]) * size * 0.8
        wrap_width = options.get("width", text_width)
        width = min(text_width, wrap_width)
        height = size * 1.6 * max(1, math.ceil(text_width / max(1, wrap_width)))
        if options.get("angle") in (90, 270):
            width, height = height, width
        anchor = options.get("anchor", "center")
        left = x if anchor.endswith("w") else x - width if anchor.endswith("e") else x - width / 2
        top = y if anchor.startswith("n") else y - height if anchor.startswith("s") else y - height / 2
        return left, top, left + width, top + height

    def coords(self, item, *coords):
        kind, _old, options = self.items[item]
        self.items[item] = kind, coords, options

    def itemconfigure(self, item, **options):
        self.items[item][2].update(options)

    def delete(self, item):
        if item == "all":
            self.items.clear()
        else:
            del self.items[item]

    def tagged(self, tag):
        return [key for key, (_, _, options) in self.items.items() if options.get("tags") == tag]


def overlaps(first, second):
    return (first[0] < second[2] and second[0] < first[2]
            and first[1] < second[3] and second[1] < first[3])


@pytest.mark.parametrize("width", [320, 420, 600, 1000])
def test_title_and_all_legend_values_have_separate_unclipped_space(width):
    canvas = Canvas(width)

    top = canvas._draw_header(width)

    title = canvas.bbox(canvas.tagged("chart-title")[0])
    boxes = [canvas.bbox(item) for item in canvas.tagged("chart-legend")]
    assert len(boxes) == 3
    for index, box in enumerate(boxes):
        assert not overlaps(title, box)
        assert 0 <= box[0] < box[2] <= width
        assert box[3] < top
        assert all(not overlaps(box, other) for other in boxes[index + 1:])


def test_legend_wraps_instead_of_overlapping_title_when_window_narrows():
    narrow = Canvas(420)
    wide = Canvas(1000)

    narrow_top = narrow._draw_header(narrow.width)
    wide_top = wide._draw_header(wide.width)

    assert narrow_top > wide_top
    assert len({narrow.bbox(item)[1] for item in narrow.tagged("chart-legend")}) > 1


def test_plot_starts_below_legend_and_tick_labels_clear_vertical_axis_titles():
    canvas = Canvas(520)

    DualAxisTrendChart.redraw(canvas)

    legend_bottom = max(canvas.bbox(item)[3] for item in canvas.tagged("chart-legend"))
    grid_lines = [coords for kind, coords, options in canvas.items.values()
                  if kind == "line" and options.get("width") == 1]
    assert len(grid_lines) == 5
    assert min(coords[1] for coords in grid_lines) > legend_bottom
    axis_titles = [canvas.bbox(key) for key, (_, _, data) in canvas.items.items() if "angle" in data]
    for item in canvas.tagged("chart-tick"):
        assert all(not overlaps(canvas.bbox(item), title) for title in axis_titles)


def test_tiny_canvas_reports_insufficient_space_instead_of_clipping_plot():
    canvas = Canvas(220, height=220)

    DualAxisTrendChart.redraw(canvas)

    assert any(data.get("text") == "Enlarge the window to view the plot"
               for _kind, _coords, data in canvas.items.values())
    assert not canvas.tagged("chart-tick")


@pytest.mark.parametrize("width, columns", [(700, 1), (1000, 2)])
def test_device_cards_reflow_without_recreating_widgets(width, columns):
    positions = {}
    parent = SimpleNamespace(columnconfigure=lambda *args, **kwargs: None)
    cards = []
    for index, required in enumerate((360, 300, 460, 340)):
        cards.append(SimpleNamespace(
            master=parent, winfo_reqwidth=lambda required=required: required,
            grid=lambda index=index, **kwargs: positions.update({index: kwargs}),
        ))
    app = SimpleNamespace(_device_cards=tuple(cards), _device_card_columns=None)

    ControlDashboard._layout_device_cards(app, SimpleNamespace(width=width))

    assert len(positions) == 4
    assert [(positions[index]["row"], positions[index]["column"]) for index in range(4)] == [
        divmod(index, columns) for index in range(4)
    ]


@pytest.mark.parametrize("delta, steps", [(120, -1), (-120, 1), (1, -1), (-2, 1)])
def test_scroll_panel_handles_windows_and_mac_wheel_deltas(delta, steps):
    movements = []
    canvas = SimpleNamespace(
        bbox=lambda _tag: (0, 0, 400, 900), winfo_height=lambda: 400,
        yview_scroll=lambda count, unit: movements.append((count, unit)),
    )
    panel = SimpleNamespace(canvas=canvas)
    child = SimpleNamespace(master=panel)

    assert ScrollablePanel._wheel(panel, SimpleNamespace(widget=child, delta=delta)) == "break"
    assert movements == [(steps, "units")]
