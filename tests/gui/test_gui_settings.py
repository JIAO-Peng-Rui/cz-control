from decimal import Decimal
import json

import pytest

from cz_control.gui.settings import (
    load_connection_addresses, save_connection_addresses,
    load_translation_limits, save_translation_limits,
)


def test_missing_limit_file_uses_current_measured_range(tmp_path) -> None:
    assert load_translation_limits(tmp_path / "missing.json") == (
        Decimal("-300"),
        Decimal("20"),
    )


def test_rebased_limits_round_trip_exactly(tmp_path) -> None:
    path = tmp_path / "limits.json"

    save_translation_limits(Decimal("-275.25"), Decimal("44.75"), path)

    assert load_translation_limits(path) == (
        Decimal("-275.25"),
        Decimal("44.75"),
    )


def test_invalid_persisted_limit_order_is_rejected(tmp_path) -> None:
    path = tmp_path / "limits.json"
    path.write_text(
        '{"minimum_position_mm": "20", "maximum_position_mm": "-300"}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_translation_limits(path)


def test_confirmed_addresses_round_trip_without_restoring_control_permissions(tmp_path):
    path = tmp_path / "settings" / "devices.json"
    assert load_connection_addresses(path) == {}
    addresses = dict(generator_port="COM7", rotation_port="/dev/cu.rotation",
                     balance_port="COM8", translation_host="192.168.33.1", translation_port=503)
    save_connection_addresses({**addresses, "allow_controls": True, "simulation": False,
                               "maximum_power": 100}, path)
    assert load_connection_addresses(path) == addresses
    assert json.loads(path.read_text()) == {"schema": 1, "addresses": addresses}


def test_new_confirmed_port_updates_one_role_and_keeps_offline_endpoints(tmp_path):
    path = tmp_path / "devices.json"
    save_connection_addresses(dict(generator_port="COM7", balance_port="COM8"), path)
    save_connection_addresses(dict(generator_port="COM17", balance_port=""), path)
    assert load_connection_addresses(path) == dict(generator_port="COM17", balance_port="COM8")
    before = path.stat().st_mtime_ns
    save_connection_addresses(dict(generator_port="COM17"), path)
    assert path.stat().st_mtime_ns == before


@pytest.mark.parametrize("payload", ["{broken", "[]", '{"schema": 2, "addresses": {}}',
    '{"schema": 1, "addresses": {"translation_port": 0}}',
    '{"schema": 1, "addresses": {"translation_port": true}}',
    '{"schema": 1, "addresses": {"generator_port": 42}}'])
def test_invalid_address_cache_is_rejected_and_can_be_replaced_by_verified_data(tmp_path, payload):
    path = tmp_path / "devices.json"
    path.write_text(payload)
    with pytest.raises(ValueError, match="Could not read saved device addresses"):
        load_connection_addresses(path)
    save_connection_addresses({"generator_port": "COM4"}, path)
    assert load_connection_addresses(path) == {"generator_port": "COM4"}
