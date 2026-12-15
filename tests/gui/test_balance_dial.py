from decimal import Decimal
import math

import pytest

from cz_control.gui.balance_widgets import dial_ticks, dial_labels


def test_dial_reports_actual_weight_at_fixed_top_pointer():
    ticks = dial_ticks(Decimal("245.0"))
    angle, label, major = next(item for item in ticks if item[1] == "245.0")
    assert angle == pytest.approx(-math.pi / 2)
    assert major


def test_scale_plate_rotates_while_pointer_stays_fixed():
    before = next(item[0] for item in dial_ticks(Decimal("245.0")) if item[1] == "245.0")
    after = next(item[0] for item in dial_ticks(Decimal("245.1")) if item[1] == "245.0")
    assert after - before == pytest.approx(-math.radians(16))


def test_dial_uses_real_increment_and_rejects_nonfinite_readings():
    assert not dial_ticks(Decimal("NaN"))
    assert not dial_ticks(Decimal("Infinity"))
    ticks = dial_ticks(Decimal("0"))
    angles = [item[0] for item in ticks]
    assert angles[1] - angles[0] == pytest.approx(math.radians(3.2))


@pytest.mark.parametrize("value", ["-0.2", "0", "245", "-245.2", "1234.6"])
@pytest.mark.parametrize("width,height", [(320, 170), (420, 240), (600, 270)])
def test_large_dial_labels_keep_pointer_value_visible_without_collisions(value, width, height):
    radius = min(width / 2 - 28, height * .78)
    measure = lambda label: len(label) * 12
    labels = dial_labels(dial_ticks(Decimal(value)), cx=width / 2, cy=radius + 20,
        radius=radius, measure=measure, line_height=27, width=width, bottom=height - 32)
    assert labels
    assert labels[0][2] == f"{Decimal(value):.1f}".replace("-", "−")
    boxes = [(x - measure(label) / 2, y - 13.5, x + measure(label) / 2, y + 13.5)
             for x, y, label in labels]
    for index, box in enumerate(boxes):
        assert 0 <= box[0] < box[2] <= width
        assert box[3] < height - 31
        for other in boxes[index + 1:]:
            assert not (box[0] < other[2] and box[2] > other[0] and box[1] < other[3] and box[3] > other[1])
    if Decimal(value) < 0:
        assert labels[0][2].startswith("−")
