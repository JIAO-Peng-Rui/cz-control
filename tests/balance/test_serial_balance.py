from __future__ import annotations

from decimal import Decimal

from cz_control.devices.balance import SerialBalance
from cz_control.devices.balance import serial_balance as serial_balance_module


class FakeSerial:
    def __init__(self, **kwargs: object) -> None:
        self.is_open = True
        self.timeout = kwargs["timeout"]
        self.writes: list[bytes] = []
        self.timeouts_during_read: list[object] = []

    def reset_input_buffer(self) -> None:
        pass

    def write(self, data: bytes) -> int:
        self.writes.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def readline(self) -> bytes:
        self.timeouts_during_read.append(self.timeout)
        return b"T S      500.125 g\r\n"

    def close(self) -> None:
        self.is_open = False


def test_tare_sends_exact_command_and_uses_stable_timeout(monkeypatch: object) -> None:
    fake = FakeSerial(timeout=2.0)
    monkeypatch.setattr(  # type: ignore[attr-defined]
        serial_balance_module.serial,
        "Serial",
        lambda **kwargs: fake,
    )
    balance = SerialBalance()

    result = balance.tare()

    assert fake.writes == [b"T\r\n"]
    assert fake.timeouts_during_read == [30.0]
    assert fake.timeout == 2.0
    assert result.tare_value == Decimal("500.125")
