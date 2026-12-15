"""All automatic writes of the removable design edition stay inside its folder."""

from pathlib import Path


def edition_directory() -> Path:
    project = Path(__file__).resolve().parents[2]
    # Managed Windows versions share one stable data directory across upgrades.
    # A normal source checkout (including the independent Mac app) stays local.
    root = project.parent.parent
    if project.parent.name == "versions" and (root / ".cz-testing").is_file():
        return root
    return project


def configuration_directory() -> Path:
    return edition_directory() / "local-data" / "config"


def recording_directory() -> Path:
    return edition_directory() / "local-data" / "recordings"
