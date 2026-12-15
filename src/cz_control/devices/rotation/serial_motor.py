"""Thread-safe RS-232 driver for the Maxon DES 50/5 servoamplifier."""

from __future__ import annotations

from dataclasses import dataclass
import time
from threading import Lock
from types import TracebackType
from typing import Self

import serial

from .errors import (
    RotationCommandRejected,
    RotationProtocolError,
    RotationSafetyError,
    RotationTimeoutError,
)
from .model import ControllerStatus, ControllerVersion, VelocityReading
from .protocol import (
    ACK,
    NACK,
    decode_words,
    encode_frame_tail,
    frame_crc,
    signed_word,
    word_as_signed,
)


@dataclass(frozen=True, slots=True)
class RotationSerialSettings:
    port: str = "/dev/cu.usbserial-2140"
    baudrate: int = 38400
    timeout_seconds: float = 0.2
    trials: int = 4
    max_abs_speed_rpm: int = 100

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.trials < 1:
            raise ValueError("trials must be at least 1")
        if not 1 <= self.max_abs_speed_rpm <= 32767:
            raise ValueError("max_abs_speed_rpm must be between 1 and 32767")


class SerialRotationMotor:
    """Synchronous Maxon DES driver intended to run outside the GUI thread."""

    def __init__(self, settings: RotationSerialSettings | None = None) -> None:
        self.settings = settings or RotationSerialSettings()
        self._connection: serial.Serial | None = None
        self._lock = Lock()

    @property
    def is_connected(self) -> bool:
        return self._connection is not None and self._connection.is_open

    def connect(self) -> None:
        if self.is_connected:
            return
        self._connection = serial.Serial(
            port=self.settings.port,
            baudrate=self.settings.baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self.settings.timeout_seconds,
            write_timeout=self.settings.timeout_seconds,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        )
        self._connection.reset_input_buffer()
        self._connection.reset_output_buffer()

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def identify(self) -> ControllerVersion:
        words = self._command(0x1A, (0,), response=True)
        if len(words) != 4:
            raise RotationProtocolError(f"ReadVersion returned {len(words)} words, expected 4")
        return ControllerVersion(*words)

    def read_status(self) -> ControllerStatus:
        words = self._command(0x01, (0,), response=True)
        if len(words) != 1:
            raise RotationProtocolError("ReadSysStatus did not return one word")
        return ControllerStatus(words[0])

    def read_errors(self) -> int:
        words = self._command(0x02, (0,), response=True)
        if len(words) != 1:
            raise RotationProtocolError("ReadError did not return one word")
        return words[0]

    def read_velocity(self, *, realtime: bool = False) -> VelocityReading:
        words = self._command(0x28, (int(realtime),), response=True)
        if len(words) != 2:
            raise RotationProtocolError("ReadVelocityIsMust did not return two words")
        return VelocityReading.now(word_as_signed(words[0]), word_as_signed(words[1]))

    def set_speed_rpm(self, rpm: int) -> None:
        if isinstance(rpm, bool) or not isinstance(rpm, int):
            raise TypeError("rpm must be an integer")
        if abs(rpm) > self.settings.max_abs_speed_rpm:
            raise RotationSafetyError(
                f"Requested {rpm} rpm exceeds the configured ±"
                f"{self.settings.max_abs_speed_rpm} rpm safety limit"
            )
        self._command(0x21, (signed_word(rpm),), response=False)

    def enable(self) -> None:
        self._command(0x05, (1,), response=False)

    def disable(self) -> None:
        self._command(0x05, (0,), response=False)

    def safe_stop(self) -> None:
        """Request zero speed and disable; attempt disable even if zeroing fails."""
        zero_error: Exception | None = None
        try:
            self.set_speed_rpm(0)
        except Exception as error:  # preserve the first failure after trying disable
            zero_error = error
        try:
            self.disable()
        except Exception:
            if zero_error is None:
                raise
        if zero_error is not None:
            raise zero_error

    def ramp_to(self, target_rpm: int, *, step_rpm: int = 1, interval_seconds: float = 0.25) -> None:
        """Move the requested setpoint in integer increments.

        This is a blocking convenience for diagnostics. Future GUI code should run it
        in the device worker, never in the UI thread.
        """
        if step_rpm <= 0:
            raise ValueError("step_rpm must be positive")
        if interval_seconds < 0:
            raise ValueError("interval_seconds cannot be negative")
        # Validate the final target before making any hardware change.
        if abs(target_rpm) > self.settings.max_abs_speed_rpm:
            raise RotationSafetyError(
                f"Requested {target_rpm} rpm exceeds the configured ±"
                f"{self.settings.max_abs_speed_rpm} rpm safety limit"
            )
        current = self.read_velocity().requested_rpm
        direction = 1 if target_rpm > current else -1
        while current != target_rpm:
            delta = min(step_rpm, abs(target_rpm - current))
            current += direction * delta
            self.set_speed_rpm(current)
            if current != target_rpm:
                time.sleep(interval_seconds)

    def _command(self, opcode: int, words: tuple[int, ...], *, response: bool) -> tuple[int, ...]:
        last_error: Exception | None = None
        with self._lock:
            for trial in range(1, self.settings.trials + 1):
                try:
                    self.connect()
                    return self._command_once(opcode, words, response=response)
                except (RotationTimeoutError, RotationProtocolError, serial.SerialException) as error:
                    last_error = error
                    self.close()
                    if trial < self.settings.trials:
                        time.sleep(self.settings.timeout_seconds)
            assert last_error is not None
            raise last_error

    def _command_once(self, opcode: int, words: tuple[int, ...], *, response: bool) -> tuple[int, ...]:
        assert self._connection is not None
        self._connection.write(bytes((opcode,)))
        self._connection.flush()
        self._expect_ack("ready acknowledgement")

        self._connection.write(encode_frame_tail(opcode, words))
        self._connection.flush()
        self._expect_ack("end acknowledgement")

        return self._receive_response() if response else ()

    def _receive_response(self) -> tuple[int, ...]:
        assert self._connection is not None
        opcode_data = self._read_exact(1, "response opcode")
        opcode = opcode_data[0]
        if opcode != 0:
            self._connection.write(NACK)
            self._connection.flush()
            raise RotationProtocolError(f"Expected answer opcode 0x00, received 0x{opcode:02X}")
        self._connection.write(ACK)
        self._connection.flush()

        length_minus_one = self._read_exact(1, "response length")[0]
        word_count = length_minus_one + 1
        payload = self._read_exact(word_count * 2, "response payload")
        received_crc_bytes = self._read_exact(2, "response CRC")
        received_crc = received_crc_bytes[0] | (received_crc_bytes[1] << 8)
        words = decode_words(payload)
        expected_crc = frame_crc(opcode, words)
        if received_crc != expected_crc:
            self._connection.write(NACK)
            self._connection.flush()
            raise RotationProtocolError(
                f"Response CRC mismatch: received 0x{received_crc:04X}, "
                f"expected 0x{expected_crc:04X}"
            )
        self._connection.write(ACK)
        self._connection.flush()
        return words

    def _expect_ack(self, stage: str) -> None:
        value = self._read_exact(1, stage)
        if value == ACK:
            return
        if value == NACK:
            raise RotationCommandRejected(f"DES rejected the command during {stage}")
        raise RotationProtocolError(
            f"Unexpected byte 0x{value[0]:02X} during {stage}; expected 'O'"
        )

    def _read_exact(self, size: int, description: str) -> bytes:
        assert self._connection is not None
        result = bytearray()
        while len(result) < size:
            chunk = self._connection.read(size - len(result))
            if not chunk:
                raise RotationTimeoutError(
                    f"Timed out reading {description} from {self.settings.port}"
                )
            result.extend(chunk)
        return bytes(result)

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
