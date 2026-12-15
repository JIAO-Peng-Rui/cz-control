"""Parsing for MT-SICS weight responses."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .errors import (
    BalanceBusyError,
    BalanceOverloadError,
    BalanceProtocolError,
    BalanceTareRangeError,
    BalanceUnderloadError,
)
from .model import Stability, TareResult, WeightReading


def parse_weight_response(
    response: bytes | str,
    *,
    received_at: datetime | None = None,
) -> WeightReading:
    """Parse an MT-SICS S/SI response into a typed reading."""
    if isinstance(response, bytes):
        try:
            text = response.decode("ascii")
        except UnicodeDecodeError as error:
            raise BalanceProtocolError("Response is not ASCII MT-SICS data") from error
    else:
        text = response

    raw = text.rstrip("\r\n")
    fields = raw.split()
    if len(fields) == 2 and fields[0] == "S":
        error_status = fields[1]
        if error_status == "I":
            raise BalanceBusyError("Balance cannot execute the command right now")
        if error_status == "+":
            raise BalanceOverloadError("Balance is overloaded")
        if error_status == "-":
            raise BalanceUnderloadError("Balance is underloaded")

    if len(fields) != 4 or fields[0] != "S" or fields[1] not in {"S", "D"}:
        raise BalanceProtocolError(f"Unexpected MT-SICS response: {raw!r}")

    try:
        value = Decimal(fields[2])
    except InvalidOperation as error:
        raise BalanceProtocolError(f"Invalid weight value: {fields[2]!r}") from error

    return WeightReading(
        value=value,
        unit=fields[3],
        stability=Stability.STABLE if fields[1] == "S" else Stability.DYNAMIC,
        received_at=received_at or datetime.now(timezone.utc),
        raw_response=raw,
    )


def parse_tare_response(
    response: bytes | str,
    *,
    completed_at: datetime | None = None,
) -> TareResult:
    """Parse the acknowledgement returned by the MT-SICS T command."""
    if isinstance(response, bytes):
        try:
            text = response.decode("ascii")
        except UnicodeDecodeError as error:
            raise BalanceProtocolError("Response is not ASCII MT-SICS data") from error
    else:
        text = response

    raw = text.rstrip("\r\n")
    fields = raw.split()
    if len(fields) == 2 and fields[0] == "T":
        status = fields[1]
        if status == "I":
            raise BalanceBusyError("Balance could not complete a stable tare")
        if status in {"+", "-"}:
            raise BalanceTareRangeError("Load is outside the permitted tare range")

    if len(fields) != 4 or fields[0:2] != ["T", "S"]:
        raise BalanceProtocolError(f"Unexpected MT-SICS tare response: {raw!r}")

    try:
        tare_value = Decimal(fields[2])
    except InvalidOperation as error:
        raise BalanceProtocolError(f"Invalid tare value: {fields[2]!r}") from error

    return TareResult(
        tare_value=tare_value,
        unit=fields[3],
        completed_at=completed_at or datetime.now(timezone.utc),
        raw_response=raw,
    )
