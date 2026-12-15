from decimal import Decimal

from cz_control.devices.balance import SimulatedBalance, Stability


def test_simulator_returns_configured_dynamic_weight() -> None:
    balance = SimulatedBalance("10.000")
    balance.set_weight("10.125", stable=False)

    reading = balance.read_immediate()

    assert reading.value == Decimal("10.125")
    assert reading.stability is Stability.DYNAMIC


def test_simulator_can_supply_stable_reading() -> None:
    balance = SimulatedBalance("10.125")

    reading = balance.read_stable()

    assert reading.is_stable


def test_simulator_tare_makes_current_net_weight_zero() -> None:
    balance = SimulatedBalance("500.125")

    result = balance.tare()
    reading = balance.read_immediate()

    assert result.tare_value == Decimal("500.125")
    assert reading.value == Decimal("0.000")


def test_simulator_reports_mass_gained_after_tare() -> None:
    balance = SimulatedBalance("500.000")
    balance.tare()
    balance.set_weight("520.250")

    reading = balance.read_immediate()

    assert reading.value == Decimal("20.250")
