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


@dataclass(frozen=True)
class WindowsDesktop:
    """Primary monitor work area and vertical window decorations in Tk pixels."""
    left: int
    top: int
    width: int
    height: int
    decorations: int


def windows_desktop(width: int, height: int) -> WindowsDesktop:
    """Exclude the actual taskbar, including a taskbar above or beside the app."""
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    # Leave space for a bottom taskbar even if Windows reports no usable metrics.
    fallback = WindowsDesktop(0, 0, width, height - 48, 64)
    try:
        user = ctypes.windll.user32
        primary = user.MonitorFromWindow
        primary.argtypes = [wintypes.HWND, wintypes.DWORD]
        primary.restype = wintypes.HANDLE
        get_info = user.GetMonitorInfoW
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        get_info.restype = wintypes.BOOL
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        handle = primary(None, 1)  # MONITOR_DEFAULTTOPRIMARY
        if not handle or not get_info(handle, ctypes.byref(info)):
            return fallback
        screen, work = info.monitor, info.work
        if not (screen.left <= work.left < work.right <= screen.right
                and screen.top <= work.top < work.bottom <= screen.bottom):
            return fallback
        # Native and Tk coordinates can differ with Windows display scaling.
        sx = width / (screen.right - screen.left)
        sy = height / (screen.bottom - screen.top)
        metric = user.GetSystemMetrics
        # Caption, menu, and the frame plus padded border on both edges.
        chrome = metric(4) + metric(15) + 2 * (metric(33) + metric(92))
        return WindowsDesktop(round((work.left - screen.left) * sx),
                              round((work.top - screen.top) * sy),
                              round((work.right - work.left) * sx),
                              round((work.bottom - work.top) * sy),
                              max(64, round(chrome * sy)))
    except (AttributeError, OSError, ctypes.ArgumentError):
        return fallback


def startup_layout(screen_width: int, screen_height: int, *,
                   maximum_width: int | None = None, maximum_height: int | None = None,
                   windows: WindowsDesktop | None = None) -> StartupLayout:
    # Leave room for window decorations, menu/task bars and the Dock. Use the
    # display's logical size, so Retina/Windows display scaling is respected.
    # During macOS startup Tk can report zero metrics or its 200px
    # placeholder. Don't permanently lock the whole app to a placeholder.
    if screen_width <= 200 or screen_height <= 200:
        screen_width, screen_height = 1440, 900
        if windows is not None:
            windows = WindowsDesktop(0, 0, screen_width, screen_height - 48, 64)
    left, y = 0, 32
    if windows is not None:
        left, y = windows.left, windows.top + 16
        screen_width = windows.width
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
    # Apply the Windows frame allowance to the client height only. It must
    # not narrow the window or switch the workspace/navigation layout.
    if windows is not None:
        height = min(height, max(1, windows.height - windows.decorations - 32))
    return StartupLayout(width, height, left + max(0, (screen_width-width)//2), y, sidebar, compact)


def manual_layout(available_height, rows_height, log_height):
    """Use actual requested widget heights, including platform fonts and padding."""
    if available_height >= rows_height + log_height:
        return "below"
    if available_height >= rows_height:
        return "beside"
    return "tabs"
