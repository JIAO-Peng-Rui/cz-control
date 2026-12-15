"""Transferable launcher paths, icon alpha and Windows window identity."""

import importlib.util
from importlib.machinery import SourceFileLoader
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

from cz_control.gui import app_icon


def launcher_module():
    source=Path(__file__).resolve().parents[2]/"tools"/"create_windows_launcher.py"
    spec=importlib.util.spec_from_file_location("windows_launcher_test",source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def transferred_project(tmp_path):
    root=tmp_path/"Transferred project with spaces é $(literal)"
    (root/"tools").mkdir(parents=True)
    (root/"tools"/"windows_launch.pyw").touch()
    assets=root/"src"/"cz_control"/"gui"/"assets";assets.mkdir(parents=True)
    (assets/"cz-control.ico").touch()
    python=tmp_path/"Windows Conda"/"python.exe";python.parent.mkdir();python.touch()
    python.with_name("pythonw.exe").touch()
    return root,python


def test_local_windows_paths_and_icon_are_data_not_powershell_code(tmp_path):
    root,python=transferred_project(tmp_path);module=launcher_module();calls=[]
    def run(command,**kwargs):calls.append((command,kwargs));return SimpleNamespace(stdout="Desktop/CZ Control.lnk\n")
    assert module.create_launcher(python=python,project=root,platform="win32",run=run)=="Desktop/CZ Control.lnk"
    command,options=calls[0];config=json.loads(options["env"]["CZ_CONTROL_SHORTCUT_CONFIG"])
    assert config["pythonw"]==str(python.with_name("pythonw.exe"))
    assert config["project"]==str(root)
    assert config["destination"] is None
    assert config["icon"]==str(root/"src"/"cz_control"/"gui"/"assets"/"cz-control.ico")
    assert str(root) not in command[-1] # escaped data never becomes executable code
    assert "$cfg.icon + ',0'" in command[-1]
    assert "SpecialFolders.Item('Desktop')" in command[-1]
    assert command[:3]==["powershell.exe","-NoProfile","-NonInteractive"]
    assert options["encoding"]=="utf-8"


def test_missing_environment_or_wrong_destination_fails_before_creating_shortcut(tmp_path):
    root,python=transferred_project(tmp_path);module=launcher_module()
    with pytest.raises(ValueError,match="on the Windows computer"):
        module.create_launcher(project=root,python=python,platform="darwin")
    with pytest.raises(ValueError,match=".lnk"):
        module.launcher_configuration(tmp_path/"wrong.exe",python,root)
    python.with_name("pythonw.exe").unlink()
    with pytest.raises(ValueError,match="pythonw.exe"):
        module.launcher_configuration(python=python,project=root)


def test_all_windows_ico_sizes_have_alpha_channel():
    path=Path(__file__).resolve().parents[2]/"src"/"cz_control"/"gui"/"assets"/"cz-control.ico"
    data=path.read_bytes();reserved,kind,count=struct.unpack_from("<HHH",data)
    assert (reserved,kind)==(0,1)
    sizes=set()
    for index in range(count):
        width,height,colors,res,planes,bits,size,offset=struct.unpack_from("<BBBBHHII",data,6+16*index)
        image=data[offset:offset+size]
        assert image[:8]==b"\x89PNG\r\n\x1a\n"
        w,h,depth,color=struct.unpack_from(">IIBB",image,16)
        assert depth==8 and color==6 # true-colour RGBA; alpha is preserved
        assert w==(width or 256) and h==(height or 256)
        sizes.add(w)
    assert {16,32,48,64,128,256}<=sizes


def test_windows_app_identity_and_default_icon_use_shared_artwork(monkeypatch):
    calls=[]
    class Method:
        def __call__(self,name):calls.append(("identity",name));return 0
    import ctypes
    monkeypatch.setattr(ctypes,"windll",SimpleNamespace(shell32=SimpleNamespace(SetCurrentProcessExplicitAppUserModelID=Method())),raising=False)
    monkeypatch.setattr(app_icon.sys,"platform","win32")
    assert app_icon.configure_windows_identity()
    monkeypatch.setattr(app_icon.tk,"PhotoImage",lambda **kwargs:SimpleNamespace())
    window=SimpleNamespace(iconphoto=lambda *args:calls.append(("photo",args)),
                           iconbitmap=lambda *args,**kwargs:calls.append(("bitmap",args,kwargs)))
    assert app_icon.install_window_icon(window)
    assert calls[0]==("identity",app_icon.WINDOWS_APP_ID)
    bitmaps=[item for item in calls if item[0]=="bitmap"]
    assert bitmaps[0][2]["default"].endswith("cz-control.ico")
    assert bitmaps[1][1][0].endswith("cz-control.ico")


def test_explorer_startup_locates_conda_dlls_without_an_activated_terminal(tmp_path,monkeypatch):
    source=Path(__file__).resolve().parents[2]/"tools"/"windows_launch.pyw"
    loader=SourceFileLoader("windows_bootstrap_test",str(source))
    spec=importlib.util.spec_from_loader(loader.name,loader)
    module=importlib.util.module_from_spec(spec);loader.exec_module(module)
    prefix=tmp_path/"Conda environment";binary=prefix/"Library"/"bin";binary.mkdir(parents=True)
    (prefix/"DLLs").mkdir();calls=[]
    monkeypatch.setenv("PATH","original-search-path")
    monkeypatch.setattr(module.os,"add_dll_directory",lambda path:calls.append(path) or SimpleNamespace(close=lambda:None),raising=False)
    handles=module.prepare_environment(prefix,platform="win32")
    assert str(binary) in calls
    assert len(handles)==3
    assert module.os.environ["PATH"].endswith("original-search-path")
