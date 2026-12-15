"""In-memory rotation controller for GUI development and tests."""

from __future__ import annotations

from .errors import RotationSafetyError
from .model import ControllerStatus, ControllerVersion, VelocityReading


class SimulatedRotationMotor:
    def __init__(self, *, max_abs_speed_rpm: int = 100) -> None:
        self.max_abs_speed_rpm = max_abs_speed_rpm
        self.enabled = False
        self.requested_rpm = 0
        self.closed = False

    def identify(self) -> ControllerVersion:
        return ControllerVersion(0x1051, 0x4004, 0x00A1, 0x0001)

    def read_status(self) -> ControllerStatus:
        raw = (1 << 10) | (0b10 << 14) if self.enabled else 0
        return ControllerStatus(raw)

    def read_errors(self) -> int:
        return 0

    def read_velocity(self, *, realtime: bool = False) -> VelocityReading:
        actual = self.requested_rpm if self.enabled else 0
        return VelocityReading.now(actual, self.requested_rpm)

    def set_speed_rpm(self, rpm: int) -> None:
        if abs(rpm) > self.max_abs_speed_rpm:
            raise RotationSafetyError("simulated speed exceeds safety limit")
        self.requested_rpm = rpm

    def enable(self) -> None:
        self.enabled = True

    def disable(self) -> None:
        self.enabled = False

    def safe_stop(self) -> None:
        self.requested_rpm = 0
        self.enabled = False

    def close(self) -> None:
        self.closed = True
