from decimal import Decimal

import pytest

from cz_control.devices.translation import (
    MotionProfile,
    TranslationController,
    TranslationSafetyError,
    TranslationSafetySettings,
)


class FakeTransport:
    description = "fake"

    def __init__(self, responses: dict[str, str] | None = None) -> None:
        self.responses = responses or {}
        self.transactions: list[tuple[tuple[str, ...], str]] = []
        self.closed = False

    def transact(self, commands: tuple[str, ...], query: str) -> str:
        self.transactions.append((commands, query))
        return self.responses.get(query, "0")

    def close(self) -> None:
        self.closed = True


def test_reads_controller_position_and_velocity() -> None:
    transport = FakeTransport({"PR P": "P=512000", "PR V": "-142"})
    controller = TranslationController(transport)

    assert controller.read_position().mm == Decimal("-1")
    assert controller.read_velocity().microsteps_per_second == 142


def test_growth_velocity_avoids_legacy_vi_70_bug() -> None:
    transport = FakeTransport()
    controller = TranslationController(transport)

    controller.start_velocity("0.1", profile=MotionProfile.GROWTH)

    commands, query = transport.transactions[-1]
    assert "VI=7" in commands
    assert "VM=14" in commands
    assert "A=14" in commands
    assert "D=14" in commands
    assert "SL -14" in commands
    assert query == "PR ER"


def test_setup_speed_limit_is_checked_before_transport() -> None:
    transport = FakeTransport()
    controller = TranslationController(transport)

    with pytest.raises(ValueError):
        controller.start_velocity(121, profile=MotionProfile.SETUP)

    assert not transport.transactions


def test_position_move_requires_configured_limits() -> None:
    transport = FakeTransport()
    controller = TranslationController(transport)

    with pytest.raises(TranslationSafetyError):
        controller.move_to_mm(1, 1, profile=MotionProfile.SETUP)


def test_position_move_can_be_temporarily_unbounded_for_calibration() -> None:
    transport = FakeTransport()
    controller = TranslationController(
        transport,
        TranslationSafetySettings(allow_unbounded_positioning=True),
    )

    controller.move_to_mm("1.5", 10, profile=MotionProfile.SETUP)

    commands, _ = transport.transactions[-1]
    assert "MA -768000" in commands


def test_reference_change_rebases_existing_physical_limits() -> None:
    transport = FakeTransport({"PR P": "P=512000"})
    controller = TranslationController(
        transport,
        TranslationSafetySettings(Decimal("-10"), Decimal("20")),
    )

    update = controller.set_reference_mm(0)

    assert update.previous_position_mm == Decimal("-1")
    assert update.new_reference_mm == 0
    assert update.minimum_position_mm == Decimal("-9")
    assert update.maximum_position_mm == Decimal("21")
    assert controller.safety.minimum_position_mm == Decimal("-9")
    assert controller.safety.maximum_position_mm == Decimal("21")
    commands, _ = transport.transactions[-1]
    assert "P=0" in commands


def test_position_move_checks_limits_and_uses_ma() -> None:
    transport = FakeTransport()
    controller = TranslationController(
        transport,
        TranslationSafetySettings(Decimal("-2"), Decimal("2")),
    )

    controller.move_to_mm("1.5", 10, profile=MotionProfile.SETUP)

    commands, _ = transport.transactions[-1]
    assert "MA -768000" in commands


def test_negative_engineering_position_commands_positive_native_position() -> None:
    transport = FakeTransport()
    controller = TranslationController(
        transport,
        TranslationSafetySettings(Decimal("-60"), Decimal("1")),
    )

    controller.move_to_mm("-50", 100, profile=MotionProfile.SETUP)

    commands, _ = transport.transactions[-1]
    assert "MA 25600000" in commands


def test_verify_configuration_rejects_encoder_mode() -> None:
    transport = FakeTransport({"PR MS": "256", "PR EE": "1"})
    controller = TranslationController(transport)

    with pytest.raises(TranslationSafetyError):
        controller.verify_configuration()
