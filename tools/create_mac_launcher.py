"""Build a Finder application using the selected Conda Python, without Terminal.

Example: conda run -n cz-control python tools/create_mac_launcher.py
The default output stays in this checkout. Use --destination for installation.
"""

import argparse
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys


def create_launcher(destination,python=None,project=None,*,finder_custom_icon=False):
    project=Path(project or Path(__file__).resolve().parents[1]).resolve()
    python=Path(python or sys.executable).absolute()
    destination=Path(destination)
    if destination.suffix!=".app":raise ValueError("Destination must end in .app")
    if not python.is_file():raise ValueError("The selected Python executable does not exist")
    contents=destination/"Contents";macos=contents/"MacOS"
    macos.mkdir(parents=True,exist_ok=True)
    script="\n".join(("#!/bin/sh",
        'log_dir="$HOME/.config/cz-control"',
        'mkdir -p "$log_dir"',
        f"cd {shlex.quote(str(project))} || exit 1",
        f'export PYTHONPATH={shlex.quote(str(project/"src"))}${{PYTHONPATH:+:$PYTHONPATH}}',
        f'exec {shlex.quote(str(python))} -m cz_control.gui >>"$log_dir/launcher.log" 2>&1',""))
    executable=macos/"cz-control"
    executable.write_text(script,encoding="utf-8");executable.chmod(0o755)
    info=dict(CFBundleName="CZ Control",CFBundleDisplayName="CZ Control",
            CFBundleIdentifier="org.czcontrol.growthstation",CFBundleVersion="1.0",
            CFBundleShortVersionString="0.1.0",CFBundleExecutable="cz-control",CFBundlePackageType="APPL",
            NSHighResolutionCapable=True,NSLocalNetworkUsageDescription="Connect to the furnace translation controller on the local network.")
    icon=project/"src"/"cz_control"/"gui"/"assets"/"CZControl.icns"
    if icon.is_file():
        resources=contents/"Resources";resources.mkdir(exist_ok=True)
        shutil.copy2(icon,resources/icon.name);info["CFBundleIconFile"]=icon.name
    with (contents/"Info.plist").open("wb") as output:plistlib.dump(info,output)
    if finder_custom_icon:
        if sys.platform!="darwin":raise ValueError("Finder custom icons require macOS")
        image=project/"src"/"cz_control"/"gui"/"assets"/"cz-control-source.png"
        if not image.is_file():raise ValueError("Custom icon artwork is missing")
        subprocess.run(["/usr/bin/osascript","-l","JavaScript",str(Path(__file__).with_name("set_mac_custom_icon.js")),
                        str(image),str(destination.resolve())],check=True,capture_output=True,text=True)
    return destination


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination",type=Path,default=Path(__file__).resolve().parents[1]/"launchers"/"CZ Control.app")
    parser.add_argument("--python",type=Path,default=Path(sys.executable))
    parser.add_argument("--finder-custom-icon",action="store_true",help="Apply the transparent artwork as a custom Finder icon")
    args=parser.parse_args()
    print(create_launcher(args.destination,args.python,finder_custom_icon=args.finder_custom_icon))
