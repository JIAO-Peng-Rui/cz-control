"""Shared crucible capacities and charge-fill defaults for both workspaces."""

from decimal import Decimal

# Keep the originally supplied rounded capacities for the existing two options.
CRUCIBLES = {"50 mm": Decimal("98.175"), "40 mm": Decimal("50.265"),
             "35 mm": Decimal("33.67394626")}
DEFAULT_FILL_PERCENT = {"50 mm": "70", "40 mm": "70", "35 mm": "50"}


def default_fill_percent(selection: str) -> str:
    try:
        return DEFAULT_FILL_PERCENT[selection]
    except KeyError as error:
        raise ValueError("Choose the 50 mm, 40 mm or 35 mm crucible.") from error
