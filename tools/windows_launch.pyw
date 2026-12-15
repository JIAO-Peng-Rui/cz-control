"""Console-free source launcher. Paths belong to the transferred checkout."""

from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import os
import sys
import traceback


def prepare_environment(prefix=None,*,platform=None):
    """Make Conda DLLs available when Explorer, rather than a prompt, launches us."""
    if (platform or sys.platform)!="win32":return ()
    prefix=Path(prefix or Path(sys.executable).parent)
    directories=[p for p in (prefix,prefix/"Library"/"bin",prefix/"DLLs",prefix/"Scripts") if p.is_dir()]
    os.environ["PATH"]=os.pathsep.join([str(p) for p in directories]+[os.environ.get("PATH","")])
    handles=[]
    if hasattr(os,"add_dll_directory"):
        for directory in directories:handles.append(os.add_dll_directory(str(directory)))
    return tuple(handles)


def launch():
    project=Path(__file__).resolve().parents[1]
    os.chdir(project)
    sys.path.insert(0,str(project/"src"))
    directory=Path.home()/".config"/"cz-control"
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/"launcher.log").open("a",encoding="utf-8",buffering=1) as log:
        with redirect_stdout(log),redirect_stderr(log):
            handles=()
            try:
                handles=prepare_environment()
                from cz_control.gui.cli import main
                return main()
            except Exception:
                traceback.print_exc()
                return 1
            finally:
                for handle in handles:handle.close()


if __name__=="__main__":sys.exit(launch())
