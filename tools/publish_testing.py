"""Build the offline lab update from the exact testing commit and push that commit."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


ORIGIN = "https://github.com/JIAO-Peng-Rui/cz-control.git"
SSH_ORIGIN = "git@github.com:JIAO-Peng-Rui/cz-control.git"
BRANCH = "refs/heads/testing"
PACKAGE = "CZ-Control-update.zip"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def checked_push_url():
    # Git pushes to every configured push URL. Require one exact destination.
    url = git("remote", "get-url", "--push", "--all", "origin")
    if url not in (ORIGIN, SSH_ORIGIN):
        raise ValueError("Unexpected GitHub destination")
    return url


def build_package(revision, delivery):
    # git archive excludes the working tree, credentials, hooks and ignored data.
    raw = subprocess.check_output(["git", "archive", "--format=zip", revision])
    delivery.mkdir(parents=True, exist_ok=True)
    with ZipFile(io.BytesIO(raw)) as source, tempfile.TemporaryDirectory(dir=delivery) as temp:
        temp = Path(temp)
        files = {}
        with ZipFile(temp / PACKAGE, "w", compression=ZIP_DEFLATED) as out:
            for entry in source.infolist():
                if entry.is_dir():
                    continue
                name = entry.filename
                if not (name.startswith(("src/", "tests/", "tools/", "docs/")) or name in {
                    "launch.py", "find_generator.py", "read_translation_limits.py",
                    "environment.yml", "README.md", "pyproject.toml", "START HERE.txt",
                }):
                    continue
                data = source.read(entry)
                files[name] = hashlib.sha256(data).hexdigest()
                out.writestr("source/" + name, data)
            out.writestr("__main__.py", source.read("tools/install_windows.py"))
            out.writestr("windows_entry.py", source.read("tools/windows_entry.py"))
            out.writestr("manifest.json", json.dumps({"revision": revision, "files": files}))
        (temp / "environment.yml").write_bytes(source.read("environment.yml"))
        with ZipFile(temp / PACKAGE) as check:
            if check.testzip() is not None:
                raise ValueError("ZIP verification failed")
        artifacts = ("environment.yml", PACKAGE)
        sums = "".join(f"{hashlib.sha256((temp / name).read_bytes()).hexdigest()}  {name}\n"
                       for name in artifacts)
        (temp / "SHA256SUMS.txt").write_text(sums, encoding="ascii")
        for name in (*artifacts, "SHA256SUMS.txt"):
            os.replace(temp / name, delivery / name)


def install_hook():
    checked_push_url()
    hook = Path(git("rev-parse", "--git-path", "hooks/post-commit")).resolve()
    if hook.parent != Path(git("rev-parse", "--absolute-git-dir")) / "hooks":
        raise ValueError("This checkout already uses a custom hooks directory")
    script = ("#!/bin/sh\n# CZ Control testing publisher\n"
              'test "$(git symbolic-ref -q HEAD)" = refs/heads/testing || exit 0\n'
              f"exec {shlex.quote(sys.executable)} -I -B tools/publish_testing.py\n")
    if hook.is_symlink() or (hook.exists() and hook.read_text() != script):
        raise ValueError("An existing post-commit hook is already installed")
    hook.parent.mkdir(exist_ok=True)
    if not hook.exists():
        with hook.open("x", encoding="utf-8") as stream:
            stream.write(script)
    hook.chmod(0o700)
    print("Enabled automatic publication for this testing checkout.")


def publish(delivery, *, offline=False):
    if git("symbolic-ref", "-q", "HEAD") != BRANCH:
        raise ValueError("Switch to testing before publishing")
    revision = git("rev-parse", "--verify", "HEAD")
    build_package(revision, delivery)
    print(f"Built {delivery / PACKAGE} from {revision[:12]}", flush=True)
    status = delivery / "Sync status.txt"
    status.write_text(f"{revision}\nLocal package ready. GitHub push unconfirmed.\n", encoding="utf-8")
    if offline:
        return
    destination = checked_push_url()
    # No interactive sign-in from a hook, no forced update, no tags or other branches.
    subprocess.run(["git", "-c", "http.version=HTTP/1.1", "-c", "http.postBuffer=10485760",
                    "push", "--no-follow-tags", "origin", f"{revision}:{BRANCH}"],
                   env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/usr/bin/false"},
                   check=True, timeout=60)
    status.write_text(f"{revision}\nPushed to {destination} (testing).\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-hook", action="store_true", help="enable the Mac post-commit hook")
    parser.add_argument("--offline", action="store_true", help="only refresh the local ZIP")
    args = parser.parse_args()
    try:
        os.chdir(git("rev-parse", "--show-toplevel"))
        if args.install_hook:
            install_hook()
        else:
            publish(Path.cwd().parent / "CZ transfers" / "Windows", offline=args.offline)
    except Exception as error:
        sys.exit(f"Publication incomplete. Check your sign-in and retry python tools/publish_testing.py. {error}")
