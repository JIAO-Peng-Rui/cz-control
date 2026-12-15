from datetime import datetime, timezone
from decimal import Decimal

import pytest

from cz_control.devices.balance import (
    BalanceBusyError,
    BalanceOverloadError,
    BalanceProtocolError,
    BalanceTareRangeError,
    BalanceUnderloadError,
    Stability,
    parse_tare_response,
    parse_weight_response,
)


def test_parses_stable_weight() -> None:
    timestamp = datetime(2026, 8, 17, tzinfo=timezone.utc)
    reading = parse_weight_response(
        b"S S      100.00 g\r\n",
        received_at=timestamp,
    )

    assert reading.value == Decimal("100.00")
    assert reading.unit == "g"
    assert reading.stability is Stability.STABLE
    assert reading.received_at == timestamp


def test_parses_dynamic_weight() -> None:
    reading = parse_weight_response("S D      -12.345 g\r\n")

    assert reading.value == Decimal("-12.345")
    assert reading.stability is Stability.DYNAMIC


@pytest.mark.parametrize(
    ("response", "error_type"),
    [
        ("S I\r\n", BalanceBusyError),
        ("S +\r\n", BalanceOverloadError),
        ("S -\r\n", BalanceUnderloadError),
        ("nonsense\r\n", BalanceProtocolError),
        (b"\xff\r\n", BalanceProtocolError),
    ],
)
def test_rejects_error_or_malformed_responses(
    response: bytes | str,
    error_type: type[Exception],
) -> None:
    with pytest.raises(error_type):
        parse_weight_response(response)


def test_parses_successful_tare() -> None:
    timestamp = datetime(2026, 8, 17, tzinfo=timezone.utc)
    result = parse_tare_response(
        "T S      500.125 g\r\n",
        completed_at=timestamp,
    )

    assert result.tare_value == Decimal("500.125")
    assert result.unit == "g"
    assert result.completed_at == timestamp


@pytest.mark.parametrize(
    ("response", "error_type"),
    [
        ("T I\r\n", BalanceBusyError),
        ("T +\r\n", BalanceTareRangeError),
        ("T -\r\n", BalanceTareRangeError),
        ("T A\r\n", BalanceProtocolError),
    ],
)
def test_rejects_failed_tare_responses(
    response: str,
    error_type: type[Exception],
) -> None:
    with pytest.raises(error_type):
        parse_tare_response(response)
