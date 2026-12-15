"""MCode transports for RS-422/485 serial links and direct Ethernet."""

from __future__ import annotations

from dataclasses import dataclass
import socket
from threading import Lock
from typing import Protocol

import serial

from .errors import (
    TranslationConnectionError,
    TranslationProtocolError,
    TranslationTimeoutError,
)


class MCodeTransport(Protocol):
    @property
    def description(self) -> str: ...

    def transact(self, commands: tuple[str, ...], query: str) -> str: ...

    def close(self) -> None: ...


def _normalise_echo(line: str) -> str:
    return line.strip().lstrip(">? ").strip().upper()


class _LineTransport:
    """Shared transaction framing for MCode's CR-terminated ASCII protocol."""

    def __init__(self, *, timeout_seconds: float) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = timeout_seconds
        self._lock = Lock()

    def _connect(self) -> None:
        raise NotImplementedError

    def _write(self, data: bytes) -> None:
        raise NotImplementedError

    def _readline(self) -> str:
        raise NotImplementedError

    def transact(self, commands: tuple[str, ...], query: str) -> str:
        all_lines = (*commands, query)
        if any("\r" in item or "\n" in item for item in all_lines):
            raise ValueError("MCode commands must not contain line endings")
        echoes = {_normalise_echo(item) for item in all_lines}
        with self._lock:
            self._connect()
            try:
                for command in all_lines:
                    self._write(command.encode("ascii") + b"\r")
                for _ in range(64):
                    # The drive replaces its normal '>' prompt with '?' on a
                    # limit/error. It is framing, not part of the PR data.
                    response = self._readline().strip().lstrip(">? ").strip()
                    if not response or _normalise_echo(response) in echoes:
                        continue
                    return response
            except (OSError, serial.SerialException) as error:
                self.close()
                raise TranslationConnectionError(str(error)) from error
        raise TranslationProtocolError("too many empty or echoed MCode response lines")


@dataclass(frozen=True, slots=True)
class SerialMCodeSettings:
    port: str
    baudrate: int = 9600
    timeout_seconds: float = 1.0


class SerialMCodeTransport(_LineTransport):
    """RS-422/485 MCode carried through a USB serial adapter."""

    def __init__(self, settings: SerialMCodeSettings) -> None:
        super().__init__(timeout_seconds=settings.timeout_seconds)
        self.settings = settings
        self._serial: serial.Serial | None = None

    @property
    def description(self) -> str:
        return f"serial {self.settings.port} at {self.settings.baudrate} baud"

    def _connect(self) -> None:
        if self._serial is not None and self._serial.is_open:
            return
        try:
            self._serial = serial.Serial(
                self.settings.port,
                self.settings.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self.settings.timeout_seconds,
                write_timeout=self.settings.timeout_seconds,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
            self._serial.reset_input_buffer()
            self._serial.reset_output_buffer()
        except (OSError, serial.SerialException) as error:
            raise TranslationConnectionError(str(error)) from error

    def _write(self, data: bytes) -> None:
        assert self._serial is not None
        self._serial.write(data)
        self._serial.flush()

    def _readline(self) -> str:
        assert self._serial is not None
        data = bytearray()
        while True:
            byte = self._serial.read(1)
            if not byte:
                raise TranslationTimeoutError(f"no MCode response from {self.settings.port}")
            if byte in (b"\r", b"\n"):
                if data:
                    return data.decode("ascii", errors="replace")
                continue
            data.extend(byte)

    def close(self) -> None:
        if self._serial is not None:
            self._serial.close()
            self._serial = None


@dataclass(frozen=True, slots=True)
class TcpMCodeSettings:
    host: str
    port: int = 503
    timeout_seconds: float = 1.0


class TcpMCodeTransport(_LineTransport):
    """Direct Lexium MCode/TCP transport (normally TCP port 503)."""

    def __init__(self, settings: TcpMCodeSettings) -> None:
        super().__init__(timeout_seconds=settings.timeout_seconds)
        self.settings = settings
        self._socket: socket.socket | None = None

    @property
    def description(self) -> str:
        return f"MCode/TCP {self.settings.host}:{self.settings.port}"

    def _connect(self) -> None:
        if self._socket is not None:
            return
        try:
            self._socket = socket.create_connection(
                (self.settings.host, self.settings.port), self.settings.timeout_seconds
            )
            self._socket.settimeout(self.settings.timeout_seconds)
        except OSError as error:
            raise TranslationConnectionError(str(error)) from error

    def _write(self, data: bytes) -> None:
        assert self._socket is not None
        self._socket.sendall(data)

    def _readline(self) -> str:
        assert self._socket is not None
        data = bytearray()
        while True:
            try:
                byte = self._socket.recv(1)
            except TimeoutError as error:
                raise TranslationTimeoutError(
                    f"no MCode response from {self.settings.host}:{self.settings.port}"
                ) from error
            if not byte:
                self.close()
                raise TranslationConnectionError("MCode/TCP connection closed by device")
            if byte in (b"\r", b"\n"):
                if data:
                    return data.decode("ascii", errors="replace")
                continue
            data.extend(byte)

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None
