"""Balance-specific exceptions."""


class BalanceError(Exception):
    """Base class for balance failures."""


class BalanceTimeoutError(BalanceError):
    """The balance did not respond before the configured timeout."""


class BalanceProtocolError(BalanceError):
    """The balance returned a malformed or unexpected response."""


class BalanceBusyError(BalanceError):
    """The command was understood but is not currently executable."""


class BalanceOverloadError(BalanceError):
    """The balance reports an overload condition."""


class BalanceUnderloadError(BalanceError):
    """The balance reports an underload condition."""


class BalanceTareRangeError(BalanceError):
    """The requested tare lies outside the permitted tare range."""
