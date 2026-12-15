from decimal import Decimal

import pytest

from cz_control.devices.generator import (
    GeneratorProtocolError,
    GeneratorStatus,
    RegulationMode,
    SetpointScale,
)
from cz_control.devices.generator.protocol import decode_frame, encode_frame


def test_manual_write_setpoint_example() -> None:
    assert encode_frame(0x43, 0x00FF) == bytes.fromhex("00 43 00 FF BC")


def test_manual_read_setpoint_query() -> None:
    assert encode_frame(0xC3) == bytes.fromhex("00 C3 00 00 C3")


def test_decode_rejects_bad_manual_example_checksum() -> None:
    with pytest.raises(GeneratorProtocolError, match="Checksum mismatch"):
        decode_frame(bytes.fromhex("00 43 00 FF 06"), expected_function=0x43)


@pytest.mark.parametrize("maximum", [1000, 4095, 10000])
def test_setpoint_scale_round_trip(maximum: int) -> None:
    scale = SetpointScale(maximum)
    raw = scale.percent_to_raw("25.5")
    assert abs(scale.raw_to_percent(raw) - Decimal("25.5")) <= Decimal("0.05")


def test_status_decodes_active_regulator_separately() -> None:
    pdc_active = GeneratorStatus.now(0b010_00000, 0)
    other_active = GeneratorStatus.now(0b011_00000, 0)

    assert pdc_active.active_regulator_mode is RegulationMode.PDC
    assert other_active.active_regulator_mode is None
