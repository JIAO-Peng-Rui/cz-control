"""Rotation-motor control for the Maxon DES 50/5."""

from .errors import (
    RotationCommandRejected,
    RotationError,
    RotationProtocolError,
    RotationSafetyError,
    RotationTimeoutError,
)
from .interface import RotationMotor
from .model import ControllerStatus, ControllerVersion, VelocityReading, describe_errors
from .serial_motor import RotationSerialSettings, SerialRotationMotor
from .simulated import SimulatedRotationMotor

__all__ = [
    "ControllerStatus",
    "ControllerVersion",
    "RotationCommandRejected",
    "RotationError",
    "RotationMotor",
    "RotationProtocolError",
    "RotationSafetyError",
    "RotationSerialSettings",
    "RotationTimeoutError",
    "SerialRotationMotor",
    "SimulatedRotationMotor",
    "VelocityReading",
    "describe_errors",
]
