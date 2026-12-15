"""Shared window icon; the macOS bundle also carries the matching ICNS."""

from importlib.resources import files
import sys
import tkinter as tk

WINDOWS_APP_ID="org.czcontrol.appledesign"


def configure_windows_identity():
    """Identify our taskbar group before creating any windows."""
    if sys.platform!="win32":return False
    try:
        import ctypes
        method=ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        method.argtypes=[ctypes.c_wchar_p];method.restype=ctypes.c_long
        return method(WINDOWS_APP_ID)==0
    except (AttributeError,OSError):return False


def install_window_icon(window):
    assets=files("cz_control.gui").joinpath("assets")
    try:
        icon=tk.PhotoImage(master=window,file=str(assets.joinpath("cz-control-window.png")))
        window.iconphoto(True,icon);window._cz_window_icon=icon
        if sys.platform=="win32":
            path=str(assets.joinpath("cz-control.ico"))
            window.iconbitmap(default=path)
            window.iconbitmap(path)
    except (tk.TclError,OSError):
        # A missing platform icon must never prevent acquisition from starting.
        return False
    return True
