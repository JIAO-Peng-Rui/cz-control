"""Shared readable font roles for desktop widgets and canvas drawings."""

import sys


FAMILY = "Segoe UI" if sys.platform == "win32" else "Helvetica Neue"
MONO_FAMILY = "Consolas" if sys.platform == "win32" else "Menlo"

BODY_FONT = (FAMILY, 13)
SMALL_FONT = (FAMILY, 12)
SMALL_BOLD_FONT = (FAMILY, 12, "bold")
BUTTON_FONT = (FAMILY, 13)
ENTRY_FONT = (FAMILY, 14)
SECTION_FONT = (FAMILY, 15, "bold")
HEADING_FONT = (FAMILY, 21, "bold")
TITLE_FONT = (FAMILY, 26, "bold")
METRIC_FONT = (MONO_FAMILY, 23, "bold")
COMPACT_METRIC_FONT = (MONO_FAMILY, 18, "bold")
READOUT_FONT = (MONO_FAMILY, 14, "bold")
MONO_FONT = (MONO_FAMILY, 12)
LEGEND_FONT = (MONO_FAMILY, 12, "bold")
DIAL_FONT = (FAMILY, 17, "bold")
RULER_FONT = (MONO_FAMILY, 14, "bold")
EQUATION_FONT = (FAMILY, 20, "bold")
