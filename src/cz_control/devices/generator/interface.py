"""Interface shared by physical and simulated TRUMPF generators."""

from __future__ import annotations

from decimal import Decimal
from typing import Callable, Protocol

from .errors import GeneratorSafetyError

from .model import (
    FaultSummary,
    GeneratorStatus,
    OperatingState,
    PowerReading,
    RegulationMode,
    RemoteControlMode,
)


class PowerGenerator(Protocol):
    def read_regulation_mode(self) -> RegulationMode: ...
    def read_operating_state(self) -> OperatingState: ...
    def enable_output(self) -> None: ...
    def disable_output(self) -> None: ...
    def reset_cooling_fault(self, *, before_write: Callable[[], None]) -> None: ...
    def reset_fault(self, *, before_write: Callable[[], None]) -> None: ...
    def set_regulation_mode(self, mode: RegulationMode) -> RegulationMode: ...
    def read_power_setpoint_percent(self) -> PowerReading: ...
    def read_actual_power_percent(self) -> PowerReading: ...
    def read_status(self) -> GeneratorStatus: ...
    def read_fault_summary(self) -> FaultSummary: ...
    def validate_power_setpoint_percent(
        self, percent: Decimal | float | int | str
    ) -> Decimal: ...
    def set_power_setpoint_percent(
        self, percent: Decimal | float | int | str
    ) -> PowerReading: ...
    def close(self) -> None: ...


def check_reset_conditions(generator: PowerGenerator, *, name: str = "Fault reset",
                           before: str = "resetting a fault") -> None:
    """A reset is only sent to a generator that is OFF at zero under RS232 control."""
    status = generator.read_status()
    if status.remote_control_mode is not RemoteControlMode.RS232:
        raise GeneratorSafetyError(f"{name} requires RS232 control.")
    if (generator.read_operating_state() is not OperatingState.OFF or status.switching_on
            or generator.read_power_setpoint_percent().raw != 0):
        raise GeneratorSafetyError(f"Use Output OFF and verify a zero setpoint before {before}.")


def check_cooling_reset_conditions(generator: PowerGenerator) -> None:
    """Re-read conditions at the device just before a supervised reset."""
    check_reset_conditions(generator, name="Cooling reset", before="reviewing the fault")
    faults = generator.read_fault_summary()
    if (faults.count, faults.function_number, faults.fault_number) != (1, 519, 50):
        raise GeneratorSafetyError("Cooling reset requires 51950 to be the only pending fault. Check the panel.")
