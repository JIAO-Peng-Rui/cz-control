"""Five-byte TRUMPF Huettinger RS-232/485 protocol."""

from __future__ import annotations

from dataclasses import dataclass

from .errors import GeneratorCommandRejected, GeneratorProtocolError


ADDRESS = 0x00
ACK = 0x06
NAK = 0x15

WRITE_SETPOINT = 0x43
READ_SETPOINT = 0xC3
WRITE_REGULATION_MODE = 0x4D
READ_REGULATION_MODE = 0xCD
READ_OPERATING_STATE = 0xCF
WRITE_OPERATING_STATE = 0x4F
WRITE_SWITCHING = 0x50
WRITE_FAULT_RESET = 0x51
READ_SWITCHING = 0xD0
READ_STATUS_1 = 0xE1
READ_STATUS_2 = 0xE2
READ_FAULT_COUNT = 0xE3
READ_FAULT_FUNCTION = 0xE4
READ_FAULT_NUMBER = 0xE5
READ_ACTUAL_POWER = 0xE6
READ_ACTUAL_VOLTAGE = 0xE7
READ_ACTUAL_CURRENT = 0xE8


@dataclass(frozen=True, slots=True)
class Frame:
    address: int
    function: int
    value: int


def xor_checksum(first_four_bytes: bytes) -> int:
    if len(first_four_bytes) != 4:
        raise ValueError("TRUMPF checksum requires exactly four bytes")
    result = 0
    for value in first_four_bytes:
        result ^= value
    return result


def encode_frame(function: int, value: int = 0, *, address: int = ADDRESS) -> bytes:
    for name, item in (("address", address), ("function", function)):
        if not 0 <= item <= 0xFF:
            raise ValueError(f"{name} must fit in one byte")
    if not 0 <= value <= 0xFFFF:
        raise ValueError("value must fit in an unsigned 16-bit field")
    prefix = bytes((address, function, value >> 8, value & 0xFF))
    return prefix + bytes((xor_checksum(prefix),))


def decode_frame(data: bytes, *, expected_function: int | None = None) -> Frame:
    if len(data) != 5:
        raise GeneratorProtocolError(
            f"Expected a 5-byte TRUMPF frame, received {len(data)} bytes"
        )
    expected_checksum = xor_checksum(data[:4])
    if data[4] != expected_checksum:
        raise GeneratorProtocolError(
            f"Checksum mismatch: received 0x{data[4]:02X}, "
            f"expected 0x{expected_checksum:02X}; "
            f"frame={data.hex(' ').upper()}"
        )
    if data[0] != ADDRESS:
        raise GeneratorProtocolError(
            f"Expected generator address 0x00, received 0x{data[0]:02X}"
        )
    if data[1] == NAK:
        raise GeneratorCommandRejected("Generator rejected the command (NAK)")
    if expected_function is not None and data[1] != expected_function:
        raise GeneratorProtocolError(
            f"Expected response function 0x{expected_function:02X}, "
            f"received 0x{data[1]:02X}"
        )
    return Frame(data[0], data[1], (data[2] << 8) | data[3])


def decode_ack(data: bytes) -> None:
    frame = decode_frame(data)
    if frame.function != ACK or frame.value != 0:
        raise GeneratorProtocolError(
            "Expected acknowledgement 00 06 00 00 06, "
            f"received {data.hex(' ').upper()}"
        )


def response_function(read_function: int) -> int:
    if not read_function & 0x80:
        raise ValueError("read function must have its wait/read bit set")
    return read_function & 0x7F
