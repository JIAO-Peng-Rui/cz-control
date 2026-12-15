"""Create a Windows Desktop shortcut using this computer's Conda environment.

Run on Windows after activating cz-control and installing this project:
    python tools/create_windows_launcher.py
No packaging, administrator rights, pywin32 or console window is required.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


POWERSHELL=r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$cfg = ConvertFrom-Json $env:CZ_CONTROL_SHORTCUT_CONFIG
$shell = New-Object -ComObject WScript.Shell
if ($cfg.destination) { $path = $cfg.destination }
else { $path = Join-Path $shell.SpecialFolders.Item('Desktop') 'CZ Control.lnk' }
$directory = Split-Path -Parent $path
if (-not (Test-Path -LiteralPath $directory)) { throw 'Shortcut destination directory does not exist' }
$shortcut = $shell.CreateShortcut($path)
$shortcut.TargetPath = $cfg.pythonw
$shortcut.Arguments = '"' + $cfg.script + '"'
$shortcut.WorkingDirectory = $cfg.project
$shortcut.IconLocation = $cfg.icon + ',0'
$shortcut.Description = 'CZ Control - Crystal Growth Station'
$shortcut.WindowStyle = 1
$shortcut.Save()
if (-not (Test-Path -LiteralPath $path)) { throw 'Windows did not create the shortcut' }
Write-Output $path
'''


def launcher_configuration(destination=None,python=None,project=None):
    project=Path(project or Path(__file__).resolve().parents[1]).resolve()
    python=Path(python or sys.executable).resolve()
    pythonw=python if python.name.lower()=="pythonw.exe" else python.with_name("pythonw.exe")
    if not pythonw.is_file():raise ValueError("pythonw.exe is missing; activate the Windows cz-control Conda environment first")
    script=project/"tools"/"windows_launch.pyw"
    if project.parent.name == "versions" and (project.parent.parent/".cz-testing").is_file():
        script=project.parent.parent/"launch.py"
    icon=project/"src"/"cz_control"/"gui"/"assets"/"cz-control.ico"
    if not script.is_file() or not icon.is_file():raise ValueError("Copy the complete project, including tools and icon assets")
    target=None
    if destination is not None:
        target=Path(destination).resolve()
        if target.suffix.lower()!=".lnk":raise ValueError("Windows shortcut destination must end in .lnk")
    return dict(pythonw=str(pythonw),script=str(script),project=str(project),icon=str(icon),
                destination=str(target) if target is not None else None)


def create_launcher(destination=None,python=None,project=None,*,platform=None,run=None):
    if (platform or sys.platform)!="win32":raise ValueError("Create this shortcut on the Windows computer after transferring the project")
    configuration=launcher_configuration(destination,python,project)
    environment=os.environ.copy();environment["CZ_CONTROL_SHORTCUT_CONFIG"]=json.dumps(configuration,ensure_ascii=True)
    # Paths are JSON data, never interpolated into executable PowerShell code.
    result=(run or subprocess.run)(["powershell.exe","-NoProfile","-NonInteractive","-Command",POWERSHELL],
        env=environment,check=True,capture_output=True,text=True,encoding="utf-8")
    return result.stdout.strip()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination",type=Path,help="Optional .lnk path; default is the current user's Windows Desktop")
    parser.add_argument("--python",type=Path,help="Python or pythonw.exe from the Windows Conda environment")
    args=parser.parse_args()
    print(create_launcher(args.destination,args.python))
