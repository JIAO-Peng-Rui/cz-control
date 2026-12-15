"""Stable entry point shared by the Windows shortcut and the offline updater."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import runpy
import sys


@contextmanager
def exclusive(root):
    """Keep the selected version unchanged throughout a desktop session."""
    with (root / ".session.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("CZ Control is in use. Finish the session before updating or reopening.") from error
        yield  # Closing the file releases the lock, including on an exception.


def version_path(root, revision):
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Invalid CZ Control version")
    path = root / "versions" / revision
    if path.resolve() != path:
        raise ValueError("Unexpected redirected version directory")
    return path


def launch():
    root = Path(__file__).resolve().parent
    with exclusive(root):
        state = json.loads((root / "active.json").read_text(encoding="utf-8"))
        version = version_path(root, state["current"])
        print(f"CZ Control testing version {version.name[:12]}")
        desktop = Path(sys.executable).name.lower() == "pythonw.exe"
        script = version / ("tools/windows_launch.pyw" if desktop else "launch.py")
        runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    try:
        launch()
    except Exception as error:
        if Path(sys.executable).name.lower() == "pythonw.exe":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error), "CZ Control", 0x10)
        raise
