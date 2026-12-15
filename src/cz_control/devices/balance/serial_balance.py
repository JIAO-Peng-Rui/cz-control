"""RS-232 driver for Mettler Toledo MT-SICS balances."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from types import TracebackType
from typing import Self

import serial

from .errors import BalanceProtocolError, BalanceTimeoutError
from .model import TareResult, WeightReading
from .parser import parse_tare_response, parse_weight_response


@dataclass(frozen=True, slots=True)
class SerialSettings:
    port: str = "/dev/cu.usbserial-2110"
    baudrate: int = 9600
    data_bits: int = 7
    parity: str = serial.PARITY_NONE
    stop_bits: float = serial.STOPBITS_ONE
    xonxoff: bool = False
    timeout_seconds: float = 2.0
    stable_operation_timeout_seconds: float = 30.0


class SerialBalance:
    """Synchronous, thread-safe MT-SICS request/response driver."""

    def __init__(self, settings: SerialSettings | None = None) -> None:
        self.settings = settings or SerialSettings()
        self._connection: serial.Serial | None = None
        self._lock = Lock()

    @property
    def is_connected(self) -> bool:
        return self._connection is not None and self._connection.is_open

    def connect(self) -> None:
        if self.is_connected:
            return
        byte_size = {
            7: serial.SEVENBITS,
            8: serial.EIGHTBITS,
        }.get(self.settings.data_bits)
        if byte_size is None:
            raise ValueError("data_bits must be 7 or 8")

        self._connection = serial.Serial(
            port=self.settings.port,
            baudrate=self.settings.baudrate,
            bytesize=byte_size,
            parity=self.settings.parity,
            stopbits=self.settings.stop_bits,
            timeout=self.settings.timeout_seconds,
            write_timeout=self.settings.timeout_seconds,
            xonxoff=self.settings.xonxoff,
            rtscts=False,
            dsrdtr=False,
        )
        self._connection.reset_input_buffer()

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def identify(self) -> str:
        return self._query("I2")

    def read_stable(self) -> WeightReading:
        return parse_weight_response(
            self._query(
                "S",
                timeout_seconds=self.settings.stable_operation_timeout_seconds,
            )
        )

    def read_immediate(self) -> WeightReading:
        return parse_weight_response(self._query("SI"))

    def tare(self) -> TareResult:
        return parse_tare_response(
            self._query(
                "T",
                timeout_seconds=self.settings.stable_operation_timeout_seconds,
            )
        )

    def _query(self, command: str, *, timeout_seconds: float | None = None) -> str:
        if "\r" in command or "\n" in command:
            raise ValueError("command must not contain line terminators")
        self.connect()
        assert self._connection is not None

        with self._lock:
            previous_timeout = self._connection.timeout
            try:
                if timeout_seconds is not None:
                    self._connection.timeout = timeout_seconds
                self._connection.write(command.encode("ascii") + b"\r\n")
                self._connection.flush()
                response = self._connection.readline()
            finally:
                self._connection.timeout = previous_timeout

        if not response:
            raise BalanceTimeoutError(
                f"No response to {command!r} from {self.settings.port}"
            )
        try:
            return response.decode("ascii").rstrip("\r\n")
        except UnicodeDecodeError as error:
            raise BalanceProtocolError("Response is not ASCII MT-SICS data") from error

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
