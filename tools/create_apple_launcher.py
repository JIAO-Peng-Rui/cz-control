"""Build the removable design edition's own Finder launcher."""

from pathlib import Path
import plistlib
import shlex
import shutil
import sys


def create_launcher(project=None, python=None):
    project = Path(project or Path(__file__).resolve().parents[1])
    python = Path(python or sys.executable).absolute()
    bundle = project / "CZ apple design.app"
    contents = bundle / "Contents"
    executable = contents / "MacOS" / "cz-apple-design"
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_text("\n".join([
        "#!/bin/sh",
        'edition_dir=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd) || exit 1',
        'mkdir -p "$edition_dir/local-data" || exit 1',
        'cd "$edition_dir" || exit 1',
        f'exec {shlex.quote(str(python))} "$edition_dir/launch.py" >>"$edition_dir/local-data/launcher.log" 2>&1',
        "",
    ]), encoding="utf-8")
    executable.chmod(0o755)
    resources = contents / "Resources"
    resources.mkdir(exist_ok=True)
    shutil.copy2(project / "src/cz_control/gui/assets/CZControl.icns", resources / "CZControl.icns")
    info = dict(CFBundleName="CZ apple design", CFBundleDisplayName="CZ apple design",
        CFBundleIdentifier="org.czcontrol.appledesign", CFBundleVersion="1.0",
        CFBundleShortVersionString="0.1.0", CFBundleExecutable="cz-apple-design",
        CFBundlePackageType="APPL", CFBundleIconFile="CZControl.icns",
        NSHighResolutionCapable=True,
        NSLocalNetworkUsageDescription="Connect to the furnace translation controller when physical connection is explicitly requested.")
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(info, stream)
    return bundle


if __name__ == "__main__":
    print(create_launcher())
