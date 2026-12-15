"""Exceptions raised by the TRUMPF generator package."""


class GeneratorError(Exception):
    """Base exception for generator-control failures."""


class GeneratorTimeoutError(GeneratorError):
    """The generator did not answer before the communication timeout."""


class GeneratorProtocolError(GeneratorError):
    """The generator returned an invalid or unexpected protocol frame."""


class GeneratorCommandRejected(GeneratorProtocolError):
    """The generator returned a negative acknowledgement."""


class GeneratorSafetyError(GeneratorError, ValueError):
    """A command was blocked by the software safety policy."""
