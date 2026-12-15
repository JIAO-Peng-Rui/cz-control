from __future__ import annotations

from decimal import Decimal

import pytest

from cz_control.devices.generator import (
    GeneratorSafetyError,
    GeneratorSerialSettings,
    GeneratorTimeoutError,
    OperatingState,
    RegulationMode,
    SerialTruHeatGenerator,
)
from cz_control.devices.generator import serial_generator as serial_module
from cz_control.devices.generator.protocol import encode_frame


class FakeSerial:
    def __init__(self, incoming: bytes) -> None:
        self.incoming = bytearray(incoming)
        self.writes: list[bytes] = []
        self.is_open = True

    def reset_input_buffer(self) -> None: ...
    def reset_output_buffer(self) -> None: ...

    def write(self, data: bytes) -> int:
        self.writes.append(data)
        return len(data)

    def flush(self) -> None: ...

    def read(self, size: int) -> bytes:
        result = bytes(self.incoming[:size])
        del self.incoming[:size]
        return result

    def close(self) -> None:
        self.is_open = False


def test_read_setpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerial(encode_frame(0x43, 2048))
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(port="TEST", setpoint_scale=4095)
    )

    reading = generator.read_power_setpoint_percent()

    assert reading.raw == 2048
    assert fake.writes == [encode_frame(0xC3)]


def test_read_retries_one_corrupt_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    corrupt = bytes.fromhex("00 4D 00 02 00")
    valid = encode_frame(0x4D, RegulationMode.PDC)
    fake = FakeSerial(corrupt + valid)
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(port="TEST", timeout_seconds=0.001, trials=2)
    )

    assert generator.read_regulation_mode() is RegulationMode.PDC
    assert fake.writes == [encode_frame(0xCD), encode_frame(0xCD)]


def test_raw_diagnostic_allows_only_read_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = bytes.fromhex("00 4D 00 02 4F")
    fake = FakeSerial(reply)
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(GeneratorSerialSettings(port="TEST"))

    assert generator.read_raw_response(0xCD) == reply
    assert fake.writes == [encode_frame(0xCD)]
    with pytest.raises(ValueError, match="read-only"):
        generator.read_raw_response(0x4D)


def test_read_timeout_reports_partial_bytes_for_discovery_diagnostics(monkeypatch) -> None:
    fake = FakeSerial(bytes.fromhex("FF BF"))
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(GeneratorSerialSettings(port="TEST", trials=1))

    with pytest.raises(GeneratorTimeoutError, match="received 2/5 bytes, reply=FF BF"):
        generator.read_raw_response(0xC3)

    assert fake.writes == [encode_frame(0xC3)]


def test_write_requires_explicit_enable_and_limit() -> None:
    generator = SerialTruHeatGenerator(GeneratorSerialSettings(port="TEST"))

    with pytest.raises(GeneratorSafetyError, match="disabled"):
        generator.set_power_setpoint_percent(1)

    assert not generator.is_connected


def test_write_verifies_pdc_writes_and_reads_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = 410
    incoming = (
        encode_frame(0x4D, RegulationMode.PDC)
        + encode_frame(0x06)
        + encode_frame(0x43, raw)
    )
    fake = FakeSerial(incoming)
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(
            port="TEST",
            setpoint_scale=4095,
            writes_enabled=True,
            max_power_percent=Decimal("20"),
        )
    )

    confirmed = generator.set_power_setpoint_percent(Decimal("10"))

    assert confirmed.raw == raw
    assert fake.writes == [
        encode_frame(0xCD),
        encode_frame(0x43, raw),
        encode_frame(0xC3),
    ]


def test_non_pdc_mode_blocks_write(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerial(encode_frame(0x4D, RegulationMode.UDC))
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(
            port="TEST",
            writes_enabled=True,
            max_power_percent=20,
        )
    )

    with pytest.raises(GeneratorSafetyError, match="PDC"):
        generator.set_power_setpoint_percent(10)

    assert fake.writes == [encode_frame(0xCD)]


def test_mode_change_requires_explicit_enable() -> None:
    generator = SerialTruHeatGenerator(GeneratorSerialSettings(port="TEST"))

    with pytest.raises(GeneratorSafetyError, match="disabled"):
        generator.set_regulation_mode(RegulationMode.PDC)

    assert not generator.is_connected


def test_mode_change_requires_generator_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSerial(
        encode_frame(0x4D, RegulationMode.UDC)
        + encode_frame(0x4F, OperatingState.ON)
    )
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(port="TEST", mode_changes_enabled=True)
    )

    with pytest.raises(GeneratorSafetyError, match="reports OFF"):
        generator.set_regulation_mode(RegulationMode.PDC)

    assert fake.writes == [encode_frame(0xCD), encode_frame(0xCF)]


def test_mode_change_requires_zero_nominal_setpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSerial(
        encode_frame(0x4D, RegulationMode.UDC)
        + encode_frame(0x4F, OperatingState.OFF)
        + encode_frame(0x61, 0)
        + encode_frame(0x62, 0)
        + encode_frame(0x43, 1)
    )
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(port="TEST", mode_changes_enabled=True)
    )

    with pytest.raises(GeneratorSafetyError, match="exactly zero"):
        generator.set_regulation_mode(RegulationMode.PDC)

    assert fake.writes == [
        encode_frame(0xCD),
        encode_frame(0xCF),
        encode_frame(0xE1),
        encode_frame(0xE2),
        encode_frame(0xC3),
    ]


def test_mode_change_writes_once_and_verifies_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSerial(
        encode_frame(0x4D, RegulationMode.UDC)
        + encode_frame(0x4F, OperatingState.OFF)
        + encode_frame(0x61, 0)
        + encode_frame(0x62, 0)
        + encode_frame(0x43, 0)
        + encode_frame(0x06)
        + encode_frame(0x4D, RegulationMode.PDC)
    )
    monkeypatch.setattr(serial_module.serial, "Serial", lambda **kwargs: fake)
    generator = SerialTruHeatGenerator(
        GeneratorSerialSettings(port="TEST", mode_changes_enabled=True)
    )

    confirmed = generator.set_regulation_mode(RegulationMode.PDC)

    assert confirmed is RegulationMode.PDC
    assert fake.writes == [
        encode_frame(0xCD),
        encode_frame(0xCF),
        encode_frame(0xE1),
        encode_frame(0xE2),
        encode_frame(0xC3),
        encode_frame(0x4D, RegulationMode.PDC),
        encode_frame(0xCD),
    ]
