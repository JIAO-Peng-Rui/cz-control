"""Final flush and publication of completed PDF and trial ZIP files."""

import os
from types import SimpleNamespace

import pytest

from cz_control.gui import export_files


def test_flush_has_write_access_and_preserves_output_on_failure(tmp_path, monkeypatch):
    old, new = tmp_path / "calendar.pdf", tmp_path / "calendar.tmp"
    old.write_bytes(b"old")
    new.write_bytes(b"finished")

    def fail(fd):
        assert os.write(fd, b"") == 0
        raise OSError("flush failed")

    monkeypatch.setattr(export_files, "os", SimpleNamespace(fsync=fail))
    with pytest.raises(OSError, match="flush failed"):
        export_files.publish_export(new, old, overwrite=True)
    assert old.read_bytes() == b"old"
    assert new.read_bytes() == b"finished"


def test_trial_destination_created_during_export_survives(tmp_path):
    target, new = tmp_path / "trial.zip", tmp_path / "trial.tmp"
    new.write_bytes(b"new")
    target.write_bytes(b"another trial")
    with pytest.raises(FileExistsError):
        export_files.publish_export(new, target, overwrite=False)
    assert target.read_bytes() == b"another trial"
    export_files.publish_export(new, target, overwrite=True)
    assert target.read_bytes() == b"new"
    assert not new.exists()


def test_windows_no_overwrite_uses_rename_after_flush(tmp_path, monkeypatch):
    new, target = tmp_path / "trial.tmp", tmp_path / "trial.zip"
    new.write_bytes(b"trial data")
    calls = []
    windows = SimpleNamespace(name="nt", fsync=lambda fd: calls.append("flush"),
                              rename=lambda src, dst: calls.append((src, dst)))
    monkeypatch.setattr(export_files, "os", windows)
    export_files.publish_export(new, target, overwrite=False)
    assert calls == ["flush", (new, target)]
