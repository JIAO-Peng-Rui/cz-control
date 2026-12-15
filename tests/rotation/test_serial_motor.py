from __future__ import annotations

import pytest

from cz_control.devices.rotation import RotationSafetyError, SerialRotationMotor
from cz_control.devices.rotation import serial_motor as serial_motor_module
from cz_control.devices.rotation.protocol import ACK, encode_frame_tail


class FakeSerial:
    def __init__(self, incoming: bytes, **kwargs: object) -> None:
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


def _response(words: tuple[int, ...]) -> bytes:
    return b"\x00" + encode_frame_tail(0, words)


def test_identify_performs_complete_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerial(ACK + ACK + _response((0x1051, 0x4004, 0x00A1, 0x0001)))
    monkeypatch.setattr(serial_motor_module.serial, "Serial", lambda **kwargs: fake)
    motor = SerialRotationMotor()

    version = motor.identify()

    assert version.software == 0x1051
    assert version.hardware == 0x4004
    assert fake.writes == [
        b"\x1a",
        bytes.fromhex("00 00 00 0C 73"),
        ACK,
        ACK,
    ]


def test_set_speed_sends_signed_rpm_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerial(ACK + ACK)
    monkeypatch.setattr(serial_motor_module.serial, "Serial", lambda **kwargs: fake)
    motor = SerialRotationMotor()

    motor.set_speed_rpm(-1)

    assert fake.writes[0] == b"\x21"
    assert fake.writes[1] == encode_frame_tail(0x21, (0xFFFF,))


def test_speed_limit_is_checked_before_connecting() -> None:
    motor = SerialRotationMotor()

    with pytest.raises(RotationSafetyError):
        motor.set_speed_rpm(101)

    assert not motor.is_connected


def test_safe_stop_zeroes_then_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerial(ACK + ACK + ACK + ACK)
    monkeypatch.setattr(serial_motor_module.serial, "Serial", lambda **kwargs: fake)
    motor = SerialRotationMotor()

    motor.safe_stop()

    assert fake.writes == [
        b"\x21",
        encode_frame_tail(0x21, (0,)),
        b"\x05",
        encode_frame_tail(0x05, (0,)),
    ]
