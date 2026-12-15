"""Exercise the offline install and rollback without Windows, equipment or GitHub."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from cz_control import application_paths


@pytest.fixture
def installer(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import install_windows
    monkeypatch.setattr(install_windows, "preflight", lambda folder: None)
    monkeypatch.setattr(install_windows, "shortcut", lambda root, folder: None)
    return install_windows


def package(tmp_path, char, *, bad=False):
    package = tmp_path / f"version {char}.zip"
    hashes = {}
    with ZipFile(package, "w") as archive:
        for name in ("tools/windows_entry.py", "tools/windows_launch.pyw", "launch.py",
                     "environment.yml", "src/cz_control/application_paths.py", "tools/check_workstation.py"):
            archive.writestr("source/" + name, char)
            hashes[name] = hashlib.sha256(char.encode()).hexdigest()
        if bad:
            hashes["launch.py"] = "0" * 64
        archive.writestr("manifest.json", json.dumps({"revision": char * 40, "files": hashes}))
    return package


def test_update_and_rollback_preserve_data_and_current_session(tmp_path, installer, monkeypatch):
    root = tmp_path / "CZ lab é"
    first, second = package(tmp_path, "a"), package(tmp_path, "b")
    installer.install(first, root)
    def active():
        return json.loads((root / "active.json").read_text())["current"]
    def select():
        module = root / "versions" / active() / "src/cz_control/application_paths.py"
        monkeypatch.setattr(application_paths, "__file__", str(module))
    select()
    files = [application_paths.configuration_directory() / "device-addresses.json",
             application_paths.recording_directory() / "session.sqlite3"]
    for path in files:
        assert path.is_relative_to(root / "local-data")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"untouched")
    with installer.exclusive(root):
        with pytest.raises(RuntimeError, match="in use"):
            installer.install(second, root)
        assert active() == "a" * 40
    installer.install(second, root)
    installer.install(second, root)  # repeating an update must retain the rollback target
    select()
    assert active() == "b" * 40
    assert application_paths.recording_directory() == files[1].parent
    installer.install(second, root, rollback=True)
    assert active() == "a" * 40
    assert all(path.read_bytes() == b"untouched" for path in files)


def test_bad_files_or_failed_self_test_do_not_switch_versions(tmp_path, installer, monkeypatch):
    root = tmp_path / "lab"
    installer.install(package(tmp_path, "a"), root)
    state = (root / "active.json").read_bytes()
    with pytest.raises(ValueError, match="check failed"):
        installer.install(package(tmp_path, "b", bad=True), root)
    def fail(version):
        raise RuntimeError("simulation failed")
    monkeypatch.setattr(installer, "preflight", fail)
    with pytest.raises(RuntimeError, match="simulation failed"):
        installer.install(package(tmp_path, "c"), root)
    assert (root / "active.json").read_bytes() == state
    assert not (root / "versions" / ("b" * 40)).exists()


def test_unmanaged_folder_is_never_overlaid(tmp_path, installer):
    other = tmp_path / "other"
    other.mkdir()
    file = other / "launch.py"
    file.write_bytes(b"original")
    with pytest.raises(ValueError, match="overwrite"):
        installer.install(package(tmp_path, "a"), other)
    assert file.read_bytes() == b"original"


@pytest.mark.parametrize("destination", [
    "git@github.com:someone-else/cz-control.git",
    "git@github.com:JIAO-Peng-Rui/other.git",
    "https://github.com/JIAO-Peng-Rui/cz-control.git\ngit@github.com:JIAO-Peng-Rui/cz-control.git",
])
def test_publisher_rejects_other_or_multiple_push_urls(monkeypatch, destination):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import publish_testing as publisher

    def git(*args):
        assert args == ("remote", "get-url", "--push", "--all", "origin")
        return destination

    monkeypatch.setattr(publisher, "git", git)
    with pytest.raises(ValueError, match="Unexpected GitHub destination"):
        publisher.checked_push_url()


@pytest.mark.parametrize("destination", [
    "https://github.com/JIAO-Peng-Rui/cz-control.git",
    "git@github.com:JIAO-Peng-Rui/cz-control.git",
])
def test_testing_publisher_records_only_confirmed_pushes(tmp_path, monkeypatch, destination):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import publish_testing as publisher
    revision = "f" * 40
    commands = []
    def git(*args):
        return {"symbolic-ref": publisher.BRANCH, "rev-parse": revision,
                "remote": destination}[args[0]]
    def push(command, **kwargs):
        commands.append(command)
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        if len(commands) == 1:
            raise OSError("offline")
    monkeypatch.setattr(publisher, "git", git)
    monkeypatch.setattr(publisher, "build_package", lambda rev, dest: (dest / "package").write_text(rev))
    monkeypatch.setattr(publisher.subprocess, "run", push)
    with pytest.raises(OSError, match="offline"):
        publisher.publish(tmp_path)
    assert (tmp_path / "package").read_text() == revision
    assert "unconfirmed" in (tmp_path / "Sync status.txt").read_text()
    assert commands[0][-2:] == ["origin", revision + ":refs/heads/testing"]
    assert "--force" not in commands[0]
    publisher.publish(tmp_path)
    assert commands[1] == commands[0]
    assert (tmp_path / "Sync status.txt").read_text() == (
        f"{revision}\nPushed to {destination} (testing).\n"
    )
