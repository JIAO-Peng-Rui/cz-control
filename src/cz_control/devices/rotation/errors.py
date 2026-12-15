"""Exceptions raised by the rotation-motor package."""


class RotationError(Exception):
    """Base exception for rotation control failures."""


class RotationTimeoutError(RotationError):
    """The DES did not answer before the communication timeout."""


class RotationProtocolError(RotationError):
    """The DES returned an invalid or unexpected protocol frame."""


class RotationCommandRejected(RotationProtocolError):
    """The DES rejected a command with a negative acknowledgement."""


class RotationSafetyError(RotationError, ValueError):
    """A requested speed exceeds the configured software safety limit."""
