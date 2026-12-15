"""Display-based, fixed startup geometry. Values are Tk logical pixels."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StartupLayout:
    width: int
    height: int
    x: int
    y: int
    sidebar: bool
    compact: bool


def startup_layout(screen_width: int, screen_height: int, *,
                   maximum_width: int | None = None, maximum_height: int | None = None) -> StartupLayout:
    # Leave room for window decorations, menu/task bars and the Dock. Use the
    # display's logical size, so Retina/Windows display scaling is respected.
    # During macOS startup Tk can report zero metrics or its 200px
    # placeholder. Don't permanently lock the whole app to a placeholder.
    if screen_width <= 200 or screen_height <= 200:
        screen_width, screen_height = 1440, 900
    available_width = max(1, screen_width - 48)
    available_height = max(1, screen_height - 88)
    # Tk's window-manager limits account for the actual usable desktop (Dock,
    # taskbar, title bar), which can be smaller than the full display extent.
    if maximum_width is not None and maximum_width > 200:
        available_width = min(available_width, max(1, maximum_width - 24))
    if maximum_height is not None and maximum_height > 200:
        available_height = min(available_height, max(1, maximum_height - 24))
    height = min(1000, available_height)
    width = min(1600, available_width, round(height * 1.8))
    sidebar = width >= 1480 and height >= 900
    compact = height < 900 or width - (184 if sidebar else 0) < 1240
    return StartupLayout(width, height, max(0, (screen_width-width)//2), 32, sidebar, compact)


def manual_layout(available_height, rows_height, log_height):
    """Use actual requested widget heights, including platform fonts and padding."""
    if available_height >= rows_height + log_height:
        return "below"
    if available_height >= rows_height:
        return "beside"
    return "tabs"
