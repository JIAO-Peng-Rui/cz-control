"""Persistent safety bounds and confirmed instrument addresses."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from cz_control.application_paths import configuration_directory


TRANSLATION_MINIMUM_MM = Decimal("-300")
TRANSLATION_MAXIMUM_MM = Decimal("20")
ADDRESS_FIELDS = ("generator_port", "balance_port", "rotation_port", "translation_host", "translation_port")


def connection_addresses_path() -> Path:
    return configuration_directory() / "device-addresses.json"


def _validate_addresses(values: dict) -> dict:
    result = {}
    for key in ADDRESS_FIELDS:
        if key not in values:
            continue
        value = values[key]
        if key == "translation_port":
            if type(value) is not int or not 1 <= value <= 65535:
                raise ValueError("Saved translation TCP port is invalid")
        elif not isinstance(value, str) or len(value) > 512 or any(ord(char) < 32 for char in value):
            raise ValueError(f"Saved {key} is invalid")
        elif not value.strip():
            continue
        else:
            value = value.strip()
        result[key] = value
    return result


def load_connection_addresses(path: Path | None = None) -> dict:
    target = path or connection_addresses_path()
    if not target.exists():
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        if payload.get("schema") != 1 or not isinstance(payload.get("addresses"), dict):
            raise ValueError("Unsupported address file")
        return _validate_addresses(payload["addresses"])
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise ValueError(f"Could not read saved device addresses: {target}: {error}") from error


def save_connection_addresses(updates: dict, path: Path | None = None) -> dict:
    """Merge confirmed, nonempty endpoints; an offline device is not forgotten."""
    target = path or connection_addresses_path()
    try:
        previous = load_connection_addresses(target)
    except ValueError:
        previous = {}
    current = {**previous, **_validate_addresses(updates)}
    if current == previous and target.exists():
        return current
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"schema": 1, "addresses": current}, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return current


def translation_limits_path() -> Path:
    return configuration_directory() / "translation-limits.json"


def load_translation_limits(path: Path | None = None) -> tuple[Decimal, Decimal]:
    target = path or translation_limits_path()
    if not target.exists():
        return TRANSLATION_MINIMUM_MM, TRANSLATION_MAXIMUM_MM
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        minimum = Decimal(str(payload["minimum_position_mm"]))
        maximum = Decimal(str(payload["maximum_position_mm"]))
    except (OSError, KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise ValueError(f"Invalid translation-limit file: {target}") from error
    if minimum >= maximum:
        raise ValueError(f"Invalid translation-limit order in {target}")
    return minimum, maximum


def save_translation_limits(
    minimum: Decimal,
    maximum: Decimal,
    path: Path | None = None,
) -> None:
    if minimum >= maximum:
        raise ValueError("minimum translation position must be below maximum")
    target = path or translation_limits_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {
                "minimum_position_mm": str(minimum),
                "maximum_position_mm": str(maximum),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)
