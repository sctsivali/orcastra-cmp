"""`orcastra import-docker`: what it accepts from a bundle, and where that ends up."""

import io
import json
import os
import pty
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

from tests._snap_scripts import BIN, REPO, load

NEEDED = {"manifest.json": b'{"kv_secrets": 2}', "db.dump": b"PGDMP", "env.json": b'{"SECRET_KEY": "k"}',
          "vault-kv.json": b'{"orcastra/encryption-key": {"key": "x"}, "clusters/a": {"token": "y"}}'}
FILES = {"config/node_metadata.json": b'{"node": 1}', "config/deep/er/notes.txt": b"n", "uploads/iso/debian.iso": b"iso" * 1000}


@pytest.fixture
def importer(tmp_path, monkeypatch):
    data = tmp_path / "common"
    data.mkdir()
    monkeypatch.setenv("SNAP_COMMON", str(data))
    module = load("import-docker")
    module.data = data
    return module


def bundle(tmp_path: Path, files, extra=()) -> Path:
    path = tmp_path / "export.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.uid, info.gid, info.mode = len(content), 1000, 1000, 0o644
            tar.addfile(info, io.BytesIO(content))
        for info in extra:
            tar.addfile(info)
    return path


def work(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def test_files_in_subfolders_arrive(importer, tmp_path) -> None:
    folder = work(tmp_path)
    assert importer.unpack(bundle(tmp_path, {**NEEDED, **FILES}), folder) == 2
    for name, content in FILES.items():
        assert (folder / name).read_bytes() == content


@pytest.mark.parametrize("missing", sorted(NEEDED))
def test_something_else_is_no_export(importer, tmp_path, missing: str) -> None:
    files = {name: content for name, content in NEEDED.items() if name != missing}
    with pytest.raises(SystemExit, match=missing.replace(".", r"\.")):
        importer.unpack(bundle(tmp_path, files), work(tmp_path))


def test_a_file_that_is_no_archive_is_said_to_be_none(importer, tmp_path) -> None:
    path = tmp_path / "export.tar.gz"
    path.write_bytes(b"not an archive")
    with pytest.raises(SystemExit, match="cannot be read"):
        importer.unpack(path, work(tmp_path))


def _link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, target
    return info


@pytest.mark.parametrize("files, extra", [
    ({"../outside": b"x"}, ()), ({}, (_link("config/a", "/etc/passwd"),)), ({}, (_link("config/a", "../../outside"),)),
    ({}, (_link("config/dev", "", tarfile.CHRTYPE),)),
])
def test_nothing_in_a_bundle_reaches_outside_it(importer, tmp_path, files, extra) -> None:
    with pytest.raises(SystemExit, match="refusing"):
        importer.unpack(bundle(tmp_path, {**NEEDED, **files}, extra), work(tmp_path))
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("path", ["/absolute", "../../sys/policy", "a/../b"])
def test_an_odd_secret_path_is_refused_before_anything_changes(importer, tmp_path, path: str) -> None:
    files = {**NEEDED, "vault-kv.json": json.dumps({path: {"a": "b"}}).encode()}
    with pytest.raises(SystemExit, match="secret path"):
        importer.unpack(bundle(tmp_path, files), work(tmp_path))


def test_files_are_put_among_those_that_are_there(importer, tmp_path) -> None:
    folder = work(tmp_path)
    importer.unpack(bundle(tmp_path, {**NEEDED, **FILES}), folder)
    (importer.data / "config" / "deep").mkdir(parents=True)
    (importer.data / "config" / "node_metadata.json").write_text("old")
    (importer.data / "config" / "deep" / "mine.txt").write_text("mine")
    assert importer.place(folder) == len(FILES)
    for name, content in FILES.items():
        assert (importer.data / name).read_bytes() == content
    assert (importer.data / "config" / "deep" / "mine.txt").read_text() == "mine"


def test_the_two_programs_agree_on_the_settings(importer) -> None:
    text = (REPO / "snap" / "migrate" / "orcastra-export-docker.py").read_text()
    scope: dict = {}
    exec(text[text.index("KEEP_ENV = ["):text.index("# Runs inside the backend container")], scope)
    assert set(scope["KEEP_ENV"]) == importer.ALLOWED


def test_a_closed_terminal_stops_nothing(tmp_path) -> None:
    """A lost connection takes the terminal away: a signal comes, and every write to it fails."""
    snap, data = tmp_path / "snap", tmp_path / "common"
    (snap / "bin").mkdir(parents=True)
    data.mkdir()
    (snap / "bin" / "common.sh").write_text((BIN / "common.sh").read_text())
    script = f'''. "$SNAP/bin/common.sh"; carry_on "{data}/said.log"; echo first
sleep 1.5; echo second; echo third >&2; python3 -c 'print("fourth")'; touch "{data}/finished"; carried_on'''
    env = {"PATH": os.environ["PATH"], "SNAP": str(snap), "SNAP_COMMON": str(data), "SNAP_INSTANCE_NAME": "orcastra"}
    ours, theirs = pty.openpty()
    running = subprocess.Popen(["bash", "-c", script], env=env, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True)
    os.close(theirs)
    assert b"first" in os.read(ours, 100)
    os.close(ours)
    assert running.wait(timeout=20) == 0
    assert (data / "finished").exists()
    assert (data / "said.log").read_text().split() == ["first", "second", "third", "fourth"]
    assert (data / "said.log").stat().st_mode & 0o077 == 0


def test_the_last_line_is_on_the_screen_before_the_prompt(tmp_path) -> None:
    snap, data = tmp_path / "snap", tmp_path / "common"
    (snap / "bin").mkdir(parents=True)
    data.mkdir()
    (snap / "bin" / "common.sh").write_text((BIN / "common.sh").read_text())
    env = {"PATH": os.environ["PATH"], "SNAP": str(snap), "SNAP_COMMON": str(data), "SNAP_INSTANCE_NAME": "orcastra"}
    start = time.monotonic()
    done = subprocess.run(["bash", "-c", f'. "$SNAP/bin/common.sh"; carry_on "{data}/said.log"; seq 2000; carried_on'],
                          env=env, capture_output=True, text=True, timeout=20)
    assert done.stdout.split() == [str(n) for n in range(1, 2001)] and time.monotonic() - start < 10
