"""Install a private CZ Control update ZIP from an activated Anaconda prompt."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from windows_entry import exclusive, version_path


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def verify(folder, manifest):
    for name in ("launch.py", "tools/windows_entry.py", "tools/windows_launch.pyw",
                 "tools/check_workstation.py", "src/cz_control/application_paths.py", "environment.yml"):
        if name not in manifest["files"]:
            raise ValueError(f"Package is missing {name}")
    names = set()
    for name, digest in manifest["files"].items():
        relative = PureWindowsPath(name)
        if (relative.anchor or ".." in relative.parts or ":" in name or "\\" in name
                or not relative.parts or relative.parts[0].lower() in (".git", "local-data")
                or relative.as_posix() != name or name.casefold() in names):
            raise ValueError(f"Invalid package path {name}")
        names.add(name.casefold())
        path = folder / name
        if (path.resolve() != path or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError(f"Package check failed for {name}")


def stage(archive, manifest, target):
    if target.exists():
        if json.loads((target / ".version.json").read_text(encoding="utf-8")) != manifest:
            raise ValueError("This version already exists with different contents")
        verify(target, manifest)
        return
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        folder = Path(temp) / "new"
        folder.mkdir()
        for name in manifest["files"]:
            path = folder / name
            if (not path.resolve().is_relative_to(folder) or PureWindowsPath(name).anchor
                    or ".." in PureWindowsPath(name).parts or "\\" in name or ":" in name):
                raise ValueError(f"Invalid package path {name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(archive.read("source/" + name))
        verify(folder, manifest)
        (folder / ".version.json").write_text(json.dumps(manifest), encoding="utf-8")
        folder.rename(target)


def preflight(version):
    subprocess.run([sys.executable, "-I", "-B", "tools/check_workstation.py", "--headless"],
                   cwd=version, check=True, timeout=100)


def shortcut(root, version):
    # Keep one stable launch path. Copies of the shortcut also follow active.json.
    with tempfile.TemporaryDirectory(dir=root) as temp:
        link = Path(temp) / "CZ Control - Testing.lnk"
        subprocess.run([sys.executable, "-I", "-B", "tools/create_windows_launcher.py",
                        "--destination", str(link)], cwd=version, check=True,
                       stdout=subprocess.DEVNULL, timeout=30)
        os.replace(link, root / link.name)


def install(package, root, *, rollback=False):
    root = root.resolve()
    marker = root / ".cz-testing"
    if not marker.is_file():
        if rollback:
            raise ValueError("No previous installation")
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise ValueError(f"Refusing to overwrite an existing folder: {root}")
        marker.write_text("CZ Control testing v1", encoding="ascii")
    if marker.read_text(encoding="ascii") != "CZ Control testing v1":
        raise ValueError("Unrecognized installation")
    with exclusive(root):
        state = root / "active.json"
        old = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
        current = old.get("current")
        if rollback:
            if not old.get("previous"):
                raise ValueError("No previous version to restore")
            version = version_path(root, old["previous"])
            manifest = json.loads((version / ".version.json").read_text(encoding="utf-8"))
            if manifest["revision"] != version.name:
                raise ValueError("Rollback version mismatch")
            verify(version, manifest)
        else:
            with ZipFile(package) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                version = version_path(root, manifest["revision"])
                stage(archive, manifest, version)
        print(f"Checking version {version.name[:12]} in simulation...", flush=True)
        preflight(version)
        launcher = root / "launch.py"
        if not launcher.exists():
            atomic_write(launcher, (version / "tools/windows_entry.py").read_bytes())
        shortcut(root, version)
        if current != version.name:
            new = {"current": version.name, "previous": current}
            atomic_write(state, json.dumps(new).encode())
        print(f"Active version {version.name[:12]}. Open {root / 'CZ Control - Testing.lnk'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rollback", action="store_true", help="restore the previous installed program")
    options = parser.parse_args()
    if sys.platform != "win32" or sys.maxsize <= 2**32 or sys.version_info[:2] != (3, 12):
        sys.exit("Run this update in the Windows 64-bit cz-apple-test Python 3.12 environment.")
    try:
        install(Path(sys.argv[0]), Path.home() / "CZ Control Testing", rollback=options.rollback)
    except Exception as error:
        sys.exit(f"Update stopped. Check the environment and close CZ Control. {error}")
