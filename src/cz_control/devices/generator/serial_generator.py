"""Thread-safe RS-232 driver for TRUMPF TruHeat MF generators."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from glob import glob
import time
from threading import RLock
from types import TracebackType
from typing import Callable, Self

import serial

from .errors import (
    GeneratorError,
    GeneratorProtocolError,
    GeneratorSafetyError,
    GeneratorTimeoutError,
)
from .interface import check_cooling_reset_conditions, check_reset_conditions
from .model import (
    FaultSummary,
    GeneratorStatus,
    OperatingState,
    PowerReading,
    RegulationMode,
    RemoteControlMode,
    SetpointScale,
)
from .protocol import (
    READ_ACTUAL_POWER,
    READ_ACTUAL_VOLTAGE,
    READ_ACTUAL_CURRENT,
    READ_FAULT_COUNT,
    READ_FAULT_FUNCTION,
    READ_FAULT_NUMBER,
    READ_OPERATING_STATE,
    WRITE_OPERATING_STATE,
    WRITE_SWITCHING,
    WRITE_FAULT_RESET,
    READ_SWITCHING,
    READ_REGULATION_MODE,
    READ_SETPOINT,
    READ_STATUS_1,
    READ_STATUS_2,
    WRITE_SETPOINT,
    WRITE_REGULATION_MODE,
    decode_ack,
    decode_frame,
    encode_frame,
    response_function,
)


@dataclass(frozen=True, slots=True)
class GeneratorSerialSettings:
    port: str
    timeout_seconds: float = 0.5
    trials: int = 3
    setpoint_scale: int = 4095
    writes_enabled: bool = False
    max_voltage_percent: Decimal | float | int | str | None = None
    mode_changes_enabled: bool = False
    output_changes_enabled: bool = False
    max_power_percent: Decimal | float | int | str | None = None

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.trials < 1:
            raise ValueError("trials must be at least 1")
        SetpointScale(self.setpoint_scale)
        if self.max_power_percent is not None:
            maximum = Decimal(str(self.max_power_percent))
            if not Decimal("0") <= maximum <= Decimal("100"):
                raise ValueError("max_power_percent must be between 0 and 100")


class SerialTruHeatGenerator:
    """Synchronous driver intended to run in a dedicated device worker."""

    def __init__(self, settings: GeneratorSerialSettings) -> None:
        self.settings = settings
        self.scale = SetpointScale(settings.setpoint_scale)
        self._connection: serial.Serial | None = None
        self._lock = RLock()

    @property
    def is_connected(self) -> bool:
        return self._connection is not None and self._connection.is_open

    def connect(self) -> None:
        if self.is_connected:
            return
        self._connection = serial.Serial(
            port=self.settings.port,
            baudrate=9600,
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

    def read_regulation_mode(self) -> RegulationMode:
        raw = self._read_value(READ_REGULATION_MODE)
        try:
            return RegulationMode(raw)
        except ValueError as error:
            raise GeneratorProtocolError(f"Unknown regulation mode value {raw}") from error

    def read_operating_state(self) -> OperatingState:
        raw = self._read_value(READ_OPERATING_STATE)
        try:
            return OperatingState(raw)
        except ValueError as error:
            raise GeneratorProtocolError(f"Unknown operating state value {raw}") from error

    def enable_output(self, *, required_mode: RegulationMode = RegulationMode.PDC) -> None:
        """Explicit, zero-setpoint enable; never reset faults or change modes.

        Manual table 8.7 (p137): 4F needs a low-high edge; 50 releases
        switching. These writes are not retried after an uncertain reply.
        """
        self._check_output_permission()
        with self._lock:
            self._check_enable_conditions(required_mode)
            try:
                self._output_write(WRITE_SWITCHING, 0)
                self._output_write(WRITE_OPERATING_STATE, 0)
                self._output_write(WRITE_OPERATING_STATE, 1)
                if self.read_operating_state() is not OperatingState.ON:
                    raise GeneratorSafetyError("Generator did not accept ON; check the operating menu and interlocks")
                self._check_enable_conditions(required_mode)
                self._output_write(WRITE_SWITCHING, 1)
                if self._read_value(READ_SWITCHING) != 1:
                    raise GeneratorSafetyError("Generator did not release output switching")
                self._check_enable_conditions(required_mode)
            except Exception as error:
                try:
                    self.disable_output()
                except Exception as stop_error:
                    raise GeneratorSafetyError(
                        f"Output enable failed: {error}. OFF could not be confirmed: {stop_error}; check the generator panel"
                    ) from error
                raise

    def _check_enable_conditions(self, required_mode=RegulationMode.PDC) -> None:
        self._check_write_safety(Decimal(0))
        if required_mode is RegulationMode.UDC:
            limit = self.settings.max_voltage_percent
            if limit is None or not Decimal(str(limit)).is_finite() or not 0 < Decimal(str(limit)) <= 100:
                raise GeneratorSafetyError("UDC enable requires an explicit positive voltage ceiling")
        faults = self.read_fault_summary()
        if faults.count or faults.fault_number:
            raise GeneratorSafetyError(f"Output blocked by generator fault {faults.function_number}/{faults.fault_number:02d}; no automatic reset")
        if self.read_regulation_mode() is not required_mode:
            raise GeneratorSafetyError(f"Select {required_mode.name} on the generator panel before enabling output")
        if self.read_status().remote_control_mode is not RemoteControlMode.RS232:
            raise GeneratorSafetyError("Select RS232 control on the generator panel before enabling output")
        if self.read_power_setpoint_percent().raw != 0:
            raise GeneratorSafetyError("Enable output requires a zero setpoint; ramp to zero first")

    def disable_output(self) -> None:
        """Block switching and command OFF, attempting both even on failure."""
        self._check_output_permission()
        with self._lock:
            errors = []
            for function in (WRITE_SWITCHING, WRITE_OPERATING_STATE):
                try:
                    self._output_write(function, 0)
                except Exception as error:
                    errors.append(str(error))
            try:
                if self.read_operating_state() is not OperatingState.OFF or self._read_value(READ_SWITCHING) != 0:
                    errors.append("OFF / blocked-switching readback not confirmed")
            except Exception as error:
                errors.append(str(error))
            if errors:
                raise GeneratorSafetyError("Output OFF requires panel verification: " + "; ".join(errors))

    def _check_output_permission(self) -> None:
        if not self.settings.output_changes_enabled or not self.settings.writes_enabled:
            raise GeneratorSafetyError("Output ON/OFF commands are disabled on this connection")

    def reset_cooling_fault(self, *, before_write: Callable[[], None]) -> None:
        """Manual table 8.7. Reset clears all pending faults. Never retry a write."""
        self._check_output_permission()
        with self._lock:
            if self._read_value(READ_SWITCHING) != 0:
                raise GeneratorSafetyError("Use Output OFF to block switching before reviewing the fault.")
            check_cooling_reset_conditions(self)
            reply = self._transaction(encode_frame(WRITE_FAULT_RESET, 1),
                                      retry=False, before_write=before_write)
            decode_ack(reply)

    def reset_fault(self, *, before_write: Callable[[], None]) -> None:
        """Operator-requested reset of every pending fault. Never retry a write.

        The serial stand-in for the reset key on the panel, which does not
        act while the generator is under RS232 remote control. Same command
        as reset_cooling_fault, without the 51950-only condition: the caller
        is an operator who has seen the pending fault and confirmed.
        """
        self._check_output_permission()
        with self._lock:
            if self._read_value(READ_SWITCHING) != 0:
                raise GeneratorSafetyError("Use Output OFF to block switching before resetting a fault.")
            check_reset_conditions(self)
            reply = self._transaction(encode_frame(WRITE_FAULT_RESET, 1),
                                      retry=False, before_write=before_write)
            decode_ack(reply)

    def _output_write(self, function: int, value: int) -> None:
        decode_ack(self._transaction(encode_frame(function, value), retry=False))

    def set_regulation_mode(self, mode: RegulationMode) -> RegulationMode:
        try:
            requested = RegulationMode(mode)
        except ValueError as error:
            raise GeneratorSafetyError(f"Unsupported regulation mode {mode!r}") from error
        if not self.settings.mode_changes_enabled:
            raise GeneratorSafetyError("Regulation-mode changes are disabled")

        with self._lock:
            current = self.read_regulation_mode()
            if current is requested:
                return current
            operating_state = self.read_operating_state()
            if operating_state is not OperatingState.OFF:
                raise GeneratorSafetyError(
                    "Regulation mode can change only while the generator reports OFF"
                )
            status = self.read_status()
            if status.switching_on or status.contactor_on:
                raise GeneratorSafetyError(
                    "Regulation mode cannot change while switching or the contactor is on"
                )
            setpoint = self.read_power_setpoint_percent()
            if setpoint.raw != 0:
                raise GeneratorSafetyError(
                    "Regulation mode can change only with nominal setpoint exactly zero"
                )
            self._write_value(WRITE_REGULATION_MODE, int(requested))
            confirmed = self.read_regulation_mode()

        if confirmed is not requested:
            raise GeneratorProtocolError(
                f"Regulation-mode readback mismatch: wrote {requested.name}, "
                f"read {confirmed.name}"
            )
        return confirmed

    def read_power_setpoint_percent(self) -> PowerReading:
        raw = self._read_value(READ_SETPOINT)
        try:
            percent = self.scale.raw_to_percent(raw)
        except ValueError as error:
            raise GeneratorProtocolError(str(error)) from error
        return PowerReading.now(percent, raw)

    def read_actual_power_percent(self) -> PowerReading:
        raw = self._read_value(READ_ACTUAL_POWER)
        if not 0 <= raw <= 1000:
            raise GeneratorProtocolError(
                f"Actual power value {raw} is outside percentage range 0..1000"
            )
        return PowerReading.now(Decimal(raw) / Decimal("10"), raw)

    def _read_actual_percent(self, function: int) -> PowerReading:
        raw = self._read_value(function)
        if not 0 <= raw <= 1000:
            raise GeneratorProtocolError(f"Invalid percentage feedback {raw} for {function:02X}")
        return PowerReading.now(Decimal(raw) / 10, raw)

    def read_actual_voltage_percent(self) -> PowerReading:
        return self._read_actual_percent(READ_ACTUAL_VOLTAGE)

    def read_actual_current_percent(self) -> PowerReading:
        return self._read_actual_percent(READ_ACTUAL_CURRENT)

    def set_voltage_setpoint_percent(self, percent, *, before_write=None) -> PowerReading:
        value = Decimal(str(percent))
        maximum = self.settings.max_voltage_percent
        if not self.settings.writes_enabled or maximum is None:
            raise GeneratorSafetyError("UDC writes require unlocked controls and an explicit voltage ceiling")
        maximum = Decimal(str(maximum))
        if not value.is_finite() or not maximum.is_finite() or not 0 <= maximum <= 100:
            raise GeneratorSafetyError("Invalid UDC voltage or ceiling")
        raw = self.scale.percent_to_raw(value)
        if self.scale.raw_to_percent(raw) > maximum:
            raise GeneratorSafetyError("UDC voltage exceeds configured voltage ceiling")
        with self._lock:
            if self.read_regulation_mode() is not RegulationMode.UDC:
                raise GeneratorSafetyError("Voltage writes require UDC; mode will not change automatically")
            decode_ack(self._transaction(encode_frame(WRITE_SETPOINT, raw), retry=False,
                                         before_write=before_write))
            confirmed = self.read_power_setpoint_percent()
        if confirmed.raw != raw:
            raise GeneratorProtocolError("UDC setpoint readback mismatch")
        return confirmed

    def read_status(self) -> GeneratorStatus:
        return GeneratorStatus.now(
            self._read_value(READ_STATUS_1),
            self._read_value(READ_STATUS_2),
        )

    def read_fault_summary(self) -> FaultSummary:
        return FaultSummary.now(
            self._read_value(READ_FAULT_COUNT),
            self._read_value(READ_FAULT_FUNCTION),
            self._read_value(READ_FAULT_NUMBER),
        )

    def read_raw_response(self, function: int) -> bytes:
        """Send one read-only command and return its unparsed five-byte reply."""
        if not 0x80 <= function <= 0xFF:
            raise ValueError("raw diagnostics accept read-only function bytes only")
        return self._transaction(encode_frame(function))

    def set_power_setpoint_percent(
        self, percent: Decimal | float | int | str
    ) -> PowerReading:
        quantized = self.validate_power_setpoint_percent(percent)
        raw = self.scale.percent_to_raw(quantized)

        with self._lock:
            if self.read_regulation_mode() is not RegulationMode.PDC:
                raise GeneratorSafetyError(
                    "Power setpoint writes require PDC regulation mode; "
                    "the driver will not change regulation mode automatically"
                )
            self._write_value(WRITE_SETPOINT, raw)
            confirmed = self.read_power_setpoint_percent()

        if confirmed.raw != raw:
            raise GeneratorProtocolError(
                f"Setpoint readback mismatch: wrote {raw}, read {confirmed.raw}"
            )
        return confirmed

    def validate_power_setpoint_percent(
        self, percent: Decimal | float | int | str
    ) -> Decimal:
        requested = Decimal(str(percent))
        raw = self.scale.percent_to_raw(requested)
        quantized = self.scale.raw_to_percent(raw)
        self._check_write_safety(quantized)
        return quantized

    def _check_write_safety(self, quantized_percent: Decimal) -> None:
        if not self.settings.writes_enabled:
            raise GeneratorSafetyError("Setpoint writes are disabled")
        if self.settings.max_power_percent is None:
            raise GeneratorSafetyError(
                "Setpoint writes require an explicit max_power_percent safety limit"
            )
        maximum = Decimal(str(self.settings.max_power_percent))
        if quantized_percent > maximum:
            raise GeneratorSafetyError(
                f"Requested quantized setpoint {quantized_percent}% exceeds "
                f"configured maximum {maximum}%"
            )

    def _read_value(self, function: int) -> int:
        last_error: GeneratorProtocolError | None = None
        for trial in range(1, self.settings.trials + 1):
            response = self._transaction(encode_frame(function))
            try:
                return decode_frame(
                    response, expected_function=response_function(function)
                ).value
            except GeneratorProtocolError as error:
                last_error = error
                self.close()
                if trial < self.settings.trials:
                    time.sleep(self.settings.timeout_seconds)
        assert last_error is not None
        raise last_error

    def _write_value(self, function: int, value: int) -> None:
        decode_ack(self._transaction(encode_frame(function, value)))

    def _transaction(self, request: bytes, *, retry: bool = True, before_write=None) -> bytes:
        last_error: Exception | None = None
        trials = self.settings.trials if retry else 1
        with self._lock:
            for trial in range(1, trials + 1):
                try:
                    self.connect()
                    assert self._connection is not None
                    self._connection.reset_input_buffer()
                    # The mode read and connection setup can themselves take time.
                    if before_write is not None:
                        before_write()
                    self._connection.write(request)
                    self._connection.flush()
                    return self._read_exact(5)
                except (
                    GeneratorError,
                    serial.SerialException,
                    OSError,
                ) as error:
                    last_error = error
                    self.close()
                    if trial < trials:
                        time.sleep(self.settings.timeout_seconds)
            assert last_error is not None
            raise last_error

    def _read_exact(self, size: int) -> bytes:
        assert self._connection is not None
        result = bytearray()
        while len(result) < size:
            chunk = self._connection.read(size - len(result))
            if not chunk:
                raise GeneratorTimeoutError(
                    f"Timed out reading from generator on {self.settings.port}; "
                    f"received {len(result)}/{size} bytes, "
                    f"reply={result.hex(' ').upper() or '<none>'}"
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


def discover_generator_ports(
    pattern: str = "/dev/cu.usbserial-*", *, timeout_seconds: float = 0.35
) -> tuple[str, ...]:
    """Return ports that answer the documented read-only setpoint query."""
    matches: list[str] = []
    for port in sorted(glob(pattern)):
        candidate = SerialTruHeatGenerator(
            GeneratorSerialSettings(
                port=port,
                timeout_seconds=timeout_seconds,
                trials=1,
                setpoint_scale=10000,
            )
        )
        try:
            candidate.read_power_setpoint_percent()
        except (GeneratorError, serial.SerialException, OSError):
            pass
        else:
            matches.append(port)
        finally:
            candidate.close()
    return tuple(matches)
