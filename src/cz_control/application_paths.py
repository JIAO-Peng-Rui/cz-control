"""All automatic writes of the removable design edition stay inside its folder."""

from pathlib import Path


def edition_directory() -> Path:
    return Path(__file__).resolve().parents[2]


def configuration_directory() -> Path:
    return edition_directory() / "local-data" / "config"


def recording_directory() -> Path:
    return edition_directory() / "local-data" / "recordings"
