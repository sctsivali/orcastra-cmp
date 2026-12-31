"""`orcastra import-docker`: what it accepts from a bundle, and where that ends up."""

import io
import json
import os
import pty
import runpy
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
    ({}, (_link("config/dev", "", tarfile.CHRTYPE),)), ({}, (_link("config/a", "../orcastra.env"),)),
    ({}, (_link("config/a", "../secrets"),)), ({}, (_link("uploads/a", "env.json", tarfile.LNKTYPE),)),
])
def test_nothing_in_a_bundle_reaches_outside_it(importer, tmp_path, files, extra) -> None:
    with pytest.raises(SystemExit, match="refusing"):
        importer.unpack(bundle(tmp_path, {**NEEDED, **files}, extra), work(tmp_path))
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("path", ["/absolute", "../../sys/policy", "a/../b", "", "a//b", "a/", "a/./b", "a\nb"])
def test_an_odd_secret_path_is_refused_before_anything_changes(importer, tmp_path, path: str) -> None:
    files = {**NEEDED, "vault-kv.json": json.dumps({path: {"a": "b"}}).encode()}
    with pytest.raises(SystemExit, match="secret path"):
        importer.unpack(bundle(tmp_path, files), work(tmp_path))


@pytest.mark.parametrize("kv", [[], "text", {"a": "no fields"}, {"a": None}])
def test_secrets_of_another_shape_are_refused_before_anything_changes(importer, tmp_path, kv) -> None:
    with pytest.raises(SystemExit, match="vault-kv.json"):
        importer.unpack(bundle(tmp_path, {**NEEDED, "vault-kv.json": json.dumps(kv).encode()}), work(tmp_path))


@pytest.mark.parametrize("name", ["vault-kv.json", "env.json"])
def test_a_file_that_is_not_json_is_refused_before_anything_changes(importer, tmp_path, name: str) -> None:
    with pytest.raises(SystemExit, match=name):
        importer.unpack(bundle(tmp_path, {**NEEDED, name: b"{"}), work(tmp_path))


@pytest.mark.parametrize("value", [5, None, True, ["a"], *(f"a{c}b" for c in "\n\r\v\f\x00\x1c\x85\u2028\u2029")])
def test_a_setting_that_is_not_one_line_of_text_is_refused_before_anything_changes(importer, tmp_path, value) -> None:
    files = {**NEEDED, "env.json": json.dumps({"ORCASTRA_DOMAIN": value}).encode()}
    with pytest.raises(SystemExit, match="ORCASTRA_DOMAIN"):
        importer.unpack(bundle(tmp_path, files), work(tmp_path))


def test_a_file_nested_without_end_is_refused(importer, tmp_path) -> None:
    deep = b'{"SECRET_KEY": ' + b"[" * 200_000 + b"]" * 200_000 + b"}"
    with pytest.raises(SystemExit, match="env.json"):
        importer.unpack(bundle(tmp_path, {**NEEDED, "env.json": deep}), work(tmp_path))


def test_settings_that_are_no_list_of_names_are_refused(importer, tmp_path) -> None:
    with pytest.raises(SystemExit, match="env.json"):
        importer.unpack(bundle(tmp_path, {**NEEDED, "env.json": b"[]"}), work(tmp_path))


def test_a_setting_is_text_to_the_shell_however_often_it_is_taken_in(importer, tmp_path) -> None:
    odd = "it's $(touch ran) `touch ran` ; touch ran # \"x\" é"
    env = importer.data / "orcastra.env"
    env.write_text("# a comment\u2028touch ran\nSECRET_KEY=old\nBOOTSTRAP_ADMIN_TOKEN=open\n")
    folder = work(tmp_path)
    importer.unpack(bundle(tmp_path, {**NEEDED, "env.json": json.dumps({"SECRET_KEY": odd}).encode()}), folder)
    for _ in range(3):
        importer.merge_env(folder)
    bootstrap = load("bao_bootstrap")
    bootstrap.env_set("VAULT_TOKEN", "t")
    done = subprocess.run(["bash", "-c", '. ./orcastra.env; printf "%s|%s|%s" "$SECRET_KEY" "$VAULT_TOKEN" "$BOOTSTRAP_ADMIN_TOKEN"'],
                          cwd=importer.data, capture_output=True, text=True, timeout=20)
    assert done.stdout == f"{odd}|t|" and done.stderr == ""
    assert not (importer.data / "ran").exists()


def test_a_secret_goes_to_the_path_it_had(importer, tmp_path, monkeypatch) -> None:
    kv = {"team a/node?1#2%41": {"key": "x"}, "clusters/a": {"token": "y"}}
    folder = work(tmp_path)
    importer.unpack(bundle(tmp_path, {**NEEDED, "vault-kv.json": json.dumps(kv).encode()}), folder)
    (importer.data / "orcastra.env").write_text("VAULT_TOKEN=t\n")
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

    monkeypatch.setattr(importer.urllib.request, "urlopen", lambda req, timeout: asked.append(req.selector) or Answer(b"{}"))
    importer.import_kv(folder)
    assert asked == ["/v1/secret/data/team%20a/node%3F1%232%2541", "/v1/secret/data/clusters/a"]


def test_the_export_leaves_links_out_and_says_so(tmp_path, capsys) -> None:
    export = runpy.run_path(str(REPO / "snap" / "migrate" / "orcastra-export-docker.py"))
    source = tmp_path / "source"
    (source / "deep").mkdir(parents=True)
    (source / "deep" / "file").write_text("x")
    (source / "deep" / "link").symlink_to("file")
    (source / "folder").symlink_to("deep")
    export["copy_files"](str(source), str(tmp_path / "copy"))
    assert sorted(str(p.relative_to(tmp_path / "copy")) for p in (tmp_path / "copy").rglob("*")) == ["deep", "deep/file"]
    said = capsys.readouterr().out
    assert "deep/link" in said and "folder" in said


def test_an_import_that_stopped_half_way_is_known_to_the_next_start() -> None:
    command = (BIN / "orcastra").read_text()
    begun, applied, swapped = (command.index(text) for text in (': >"$HALF_IMPORT"', "import-docker.py\" apply", "RENAME TO"))
    assert begun < applied < swapped < command.index('rm -f "$HALF_IMPORT"')
    launcher = (BIN / "run-backend").read_text()
    assert launcher.index("$HALF_IMPORT") < launcher.index("bao_bootstrap.py")
    assert ".import-half" in load("backups").STATE, "it goes and comes back with the data it is about"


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


def test_a_request_snapd_refuses_is_made_again(tmp_path) -> None:
    snap, data = tmp_path / "snap", tmp_path / "common"
    (snap / "bin").mkdir(parents=True)
    data.mkdir()
    (snap / "bin" / "common.sh").write_text((BIN / "common.sh").read_text())
    script = f'''. "$SNAP/bin/common.sh"; sleep() {{ :; }}
snapctl() {{ echo "$*" >>"{data}/asked"; [ "$(wc -l <"{data}/asked")" -ge "$NEEDED" ]; }}
ask_snapd stop orcastra.backend && echo heard || echo gave-up'''
    env = {"PATH": os.environ["PATH"], "SNAP": str(snap), "SNAP_COMMON": str(data), "SNAP_INSTANCE_NAME": "orcastra"}
    for needed, said, times in ((3, "heard", 3), (99, "gave-up", 5)):
        (data / "asked").unlink(missing_ok=True)
        done = subprocess.run(["bash", "-c", script], env={**env, "NEEDED": str(needed)}, capture_output=True, text=True, timeout=20)
        assert done.stdout.strip() == said, done.stderr
        assert (data / "asked").read_text().splitlines() == ["stop orcastra.backend"] * times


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
