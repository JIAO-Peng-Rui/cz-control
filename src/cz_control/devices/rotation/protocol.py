"""Binary RS-232 framing used by the Maxon DES 50/5."""

from __future__ import annotations

from collections.abc import Iterable


ACK = b"O"
NACK = b"F"


def crc16_ccitt(values: Iterable[int]) -> int:
    """Return the DES CRC-CCITT checksum (polynomial 0x1021, initial 0)."""
    crc = 0
    for value in values:
        if not 0 <= value <= 0xFF:
            raise ValueError("CRC input values must be bytes")
        crc ^= value << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def frame_crc(opcode: int, words: Iterable[int]) -> int:
    data = tuple(_word(word) for word in words)
    crc_input = [opcode, len(data) - 1]
    for word in data:
        # DES calculates the CRC high-byte first even though words are sent LSB first.
        crc_input.extend((word >> 8, word & 0xFF))
    return crc16_ccitt(crc_input)


def encode_frame_tail(opcode: int, words: Iterable[int]) -> bytes:
    """Encode everything after the separately handshaken opcode byte."""
    data = tuple(_word(word) for word in words)
    if not data:
        raise ValueError("DES frames require at least one data word")
    checksum = frame_crc(opcode, data)
    wire = bytearray((len(data) - 1,))
    for word in data:
        wire.extend((word & 0xFF, word >> 8))
    wire.extend((checksum & 0xFF, checksum >> 8))
    return bytes(wire)


def decode_words(data: bytes) -> tuple[int, ...]:
    if len(data) % 2:
        raise ValueError("word data must contain an even number of bytes")
    return tuple(data[index] | (data[index + 1] << 8) for index in range(0, len(data), 2))


def signed_word(value: int) -> int:
    if not -32768 <= value <= 32767:
        raise ValueError("signed DES values must fit in 16 bits")
    return value & 0xFFFF


def word_as_signed(value: int) -> int:
    value = _word(value)
    return value - 0x10000 if value & 0x8000 else value


def _word(value: int) -> int:
    if not 0 <= value <= 0xFFFF:
        raise ValueError("DES words must be between 0 and 65535")
    return value
