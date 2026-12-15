"""Exceptions raised by the translation-axis package."""


class TranslationError(Exception):
    """Base exception for translation-axis failures."""


class TranslationConnectionError(TranslationError):
    """The controller could not be reached."""


class TranslationTimeoutError(TranslationConnectionError):
    """The controller did not answer before the timeout."""


class TranslationProtocolError(TranslationError):
    """The controller returned an unexpected MCode response."""


class TranslationControllerError(TranslationError):
    """The MDrive reported an error code."""

    def __init__(self, code: int, description: str | None = None) -> None:
        self.code = code
        self.description = description or "unknown controller error"
        super().__init__(f"MDrive error {code}: {self.description}")


class TranslationSafetyError(TranslationError, ValueError):
    """A request violates a configured motion safety rule."""
