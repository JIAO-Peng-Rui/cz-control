"""In-memory TRUMPF generator for GUI development and safe ramp tests."""

from __future__ import annotations

from decimal import Decimal

from .errors import GeneratorSafetyError
from .interface import check_cooling_reset_conditions, check_reset_conditions
from .model import (
    FaultSummary,
    GeneratorStatus,
    OperatingState,
    PowerReading,
    RegulationMode,
    SetpointScale,
)


class SimulatedTruHeatGenerator:
    fault = (0, 500, 0)

    def __init__(
        self,
        *,
        setpoint_scale: int = 4095,
        initial_percent: Decimal | float | int | str = 0,
        max_power_percent: Decimal | float | int | str = 100,
        regulation_mode: RegulationMode = RegulationMode.PDC,
        operating_state: OperatingState = OperatingState.OFF,
    ) -> None:
        self.scale = SetpointScale(setpoint_scale)
        self.maximum = Decimal(str(max_power_percent))
        self.mode = regulation_mode
        self.operating_state = operating_state
        self._raw_setpoint = self.scale.percent_to_raw(initial_percent)
        self.commanded_raw_values: list[int] = []
        self.load_factor = Decimal("0.63")

    def enable_output(self, *, required_mode=RegulationMode.PDC) -> None:
        if self.mode is not required_mode or self._raw_setpoint != 0:
            raise GeneratorSafetyError("Output enable requires PDC and a zero setpoint")
        self.operating_state = OperatingState.ON

    def disable_output(self) -> None:
        self.operating_state = OperatingState.OFF

    def read_regulation_mode(self) -> RegulationMode:
        return self.mode

    def read_operating_state(self) -> OperatingState:
        return self.operating_state

    def set_regulation_mode(self, mode: RegulationMode) -> RegulationMode:
        requested = RegulationMode(mode)
        if self.mode is requested:
            return self.mode
        if self.operating_state is not OperatingState.OFF:
            raise GeneratorSafetyError(
                "Regulation mode can change only while the generator reports OFF"
            )
        if self._raw_setpoint != 0:
            raise GeneratorSafetyError(
                "Regulation mode can change only with nominal setpoint exactly zero"
            )
        self.mode = requested
        return self.mode

    def read_power_setpoint_percent(self) -> PowerReading:
        return PowerReading.now(
            self.scale.raw_to_percent(self._raw_setpoint), self._raw_setpoint
        )

    def read_actual_voltage_percent(self) -> PowerReading:
        value = self.scale.raw_to_percent(self._raw_setpoint) if self.operating_state is OperatingState.ON else Decimal(0)
        return PowerReading.now(value, int(value*10))

    def read_actual_current_percent(self) -> PowerReading:
        value = min(Decimal(100), self.read_actual_voltage_percent().percent*self.load_factor)
        return PowerReading.now(value, int(value*10))

    def set_voltage_setpoint_percent(self, percent, *, before_write=None) -> PowerReading:
        if self.mode is not RegulationMode.UDC:
            raise GeneratorSafetyError("Voltage writes require UDC")
        raw = self.scale.percent_to_raw(percent)
        if before_write is not None:
            before_write()
        self._raw_setpoint = raw
        self.commanded_raw_values.append(raw)
        del self.commanded_raw_values[:-4096]
        return self.read_power_setpoint_percent()

    def read_actual_power_percent(self) -> PowerReading:
        if self.mode is RegulationMode.UDC:
            value = self.read_actual_voltage_percent().percent*self.read_actual_current_percent().percent/100
            return PowerReading.now(value, int(value*10))
        if self.operating_state is OperatingState.OFF:
            return PowerReading.now(Decimal(0), 0)
        raw = int(
            (self.scale.raw_to_percent(self._raw_setpoint) * Decimal("10")).quantize(
                Decimal("1")
            )
        )
        return PowerReading.now(Decimal(raw) / Decimal("10"), raw)

    def read_status(self) -> GeneratorStatus:
        # Station-ready + RS232; switching and contactor follow explicit enable.
        return GeneratorStatus.now(0x4303 if self.operating_state is OperatingState.ON else 0x4300, 0)

    def read_fault_summary(self) -> FaultSummary:
        return FaultSummary.now(*self.fault)

    def reset_cooling_fault(self, *, before_write) -> None:
        check_cooling_reset_conditions(self)
        before_write()
        self.fault = (0, 500, 0)

    def reset_fault(self, *, before_write) -> None:
        check_reset_conditions(self)
        before_write()
        self.fault = (0, 500, 0)

    def set_power_setpoint_percent(
        self, percent: Decimal | float | int | str
    ) -> PowerReading:
        if self.mode is not RegulationMode.PDC:
            raise GeneratorSafetyError("Power setpoint writes require PDC regulation mode")
        quantized = self.validate_power_setpoint_percent(percent)
        raw = self.scale.percent_to_raw(quantized)
        self._raw_setpoint = raw
        self.commanded_raw_values.append(raw)
        return self.read_power_setpoint_percent()

    def validate_power_setpoint_percent(
        self, percent: Decimal | float | int | str
    ) -> Decimal:
        raw = self.scale.percent_to_raw(percent)
        quantized = self.scale.raw_to_percent(raw)
        if quantized > self.maximum:
            raise GeneratorSafetyError(
                f"Requested quantized setpoint {quantized}% exceeds "
                f"configured maximum {self.maximum}%"
            )
        return quantized

    def close(self) -> None:
        pass
