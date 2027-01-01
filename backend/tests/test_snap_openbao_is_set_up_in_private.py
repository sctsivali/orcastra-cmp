"""The first start of OpenBao: whoever initialises a store owns it, so nobody else may get the chance."""

import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests._snap_scripts import BIN, load


class Store(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """As much of OpenBao as the first start talks to, on a Unix socket."""

    daemon_threads = True
    initialized = False

    def __init__(self, path: str) -> None:
        store = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self, body: dict, code: int = 200) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self.answer({"initialized": store.initialized, "sealed": True})

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                store.begun = (Path(store.data) / "openbao" / "data" / ".first").exists()
                assert self.path == "/v1/sys/init" and not store.initialized
                store.initialized = True
                self.answer({"keys_base64": ["key"], "root_token": "root"})

            def address_string(self) -> str:
                return "socket"

            def log_message(self, *_args) -> None:
                pass

        super().__init__(path, Handler)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SNAP_COMMON", str(tmp_path))
    (tmp_path / "secrets").mkdir(mode=0o700)
    (tmp_path / "orcastra.env").write_text("VAULT_TOKEN=\n")
    server = Store(str(tmp_path / "s"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.data = tmp_path
    yield server
    server.shutdown()
    server.server_close()


def first(store) -> int:
    return load("bao_bootstrap").main(["first", str(store.data / "s")])


def test_a_new_store_is_initialised_and_its_key_kept(store) -> None:
    assert first(store) == 0
    kept = store.data / "secrets" / "openbao-init.json"
    assert json.loads(kept.read_text()) == {"unseal_keys_b64": ["key"], "root_token": "root", "key_threshold": 1}
    assert kept.stat().st_mode & 0o777 == 0o600
    assert store.begun and not (store.data / "openbao" / "data" / ".first").exists()
    assert first(store) == 0, "the next start finds it as it is"


def test_a_start_that_was_cut_off_is_known_to_the_next(store, monkeypatch) -> None:
    """The store can be half made, or made while its key was still on its way to the disk."""
    bootstrap = load("bao_bootstrap")
    real = bootstrap.call

    def cut_off(method, path, **kwargs):
        real(method, path, **kwargs)
        if path == "sys/init":
            raise KeyboardInterrupt
        return 200, {"initialized": False}

    monkeypatch.setattr(bootstrap, "call", cut_off)
    with pytest.raises(KeyboardInterrupt):
        bootstrap.main(["first", str(store.data / "s")])
    assert (store.data / "openbao" / "data" / ".first").exists()
    assert not (store.data / "secrets" / "openbao-init.json").exists()


def test_a_key_that_is_there_by_then_is_never_replaced(store, monkeypatch) -> None:
    """A snapshot restored while a first start runs brings the key of its own store."""
    bootstrap = load("bao_bootstrap")
    real, kept = bootstrap.call, store.data / "secrets" / "openbao-init.json"

    def restored_meanwhile(method, path, **kwargs):
        answer = real(method, path, **kwargs)
        if path == "sys/init" and method == "POST":
            shutil.rmtree(store.data / "openbao" / "data")
            kept.parent.mkdir(exist_ok=True)
            kept.write_text("the restored key")
        return answer

    monkeypatch.setattr(bootstrap, "call", restored_meanwhile)
    with pytest.raises(SystemExit, match="restored"):
        bootstrap.main(["first", str(store.data / "s")])
    assert kept.read_text() == "the restored key"
    assert [path.name for path in kept.parent.iterdir()] == [kept.name]


def test_no_key_is_left_next_to_a_restored_store_whose_own_was_moved_off_the_host(store, monkeypatch) -> None:
    bootstrap = load("bao_bootstrap")
    real = bootstrap.call

    def restored_meanwhile(method, path, **kwargs):
        answer = real(method, path, **kwargs)
        if path == "sys/init" and method == "POST":
            (store.data / "orcastra.env").write_text("VAULT_TOKEN=of-the-restored-store\n")
        return answer

    monkeypatch.setattr(bootstrap, "call", restored_meanwhile)
    with pytest.raises(SystemExit, match="restored"):
        bootstrap.main(["first", str(store.data / "s")])
    assert list((store.data / "secrets").iterdir()) == []


def test_a_store_whose_key_was_moved_off_the_host_is_ours(store) -> None:
    store.initialized = True
    (store.data / "orcastra.env").write_text("VAULT_TOKEN=root\n")
    assert first(store) == 0


def test_a_store_somebody_else_initialised_is_named(store) -> None:
    store.initialized = True
    assert first(store) == 3
    assert not (store.data / "secrets" / "openbao-init.json").exists()


@pytest.mark.parametrize("ours", ["key", "token"])
def test_an_empty_store_is_not_opened_when_this_install_had_another(store, ours: str) -> None:
    kept = store.data / "secrets" / "openbao-init.json"
    if ours == "key":
        kept.write_text('{"unseal_keys_b64": ["old"], "root_token": "old"}')
    else:
        (store.data / "orcastra.env").write_text("VAULT_TOKEN=old\n")
    with pytest.raises(SystemExit, match="backup"):
        first(store)
    assert not store.initialized
    assert not kept.exists() or "old" in kept.read_text()


def test_over_the_port_nothing_is_ever_initialised(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SNAP_COMMON", str(tmp_path))
    bootstrap = load("bao_bootstrap")
    asked = []
    monkeypatch.setattr(bootstrap, "call", lambda method, path, **_: asked.append(path) or (200, {"initialized": False, "sealed": True}))
    with pytest.raises(SystemExit, match="initialised"):
        bootstrap.main([])
    assert asked == ["sys/seal-status"]


def test_a_store_without_our_key_is_an_error_and_not_a_success(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SNAP_COMMON", str(tmp_path))
    (tmp_path / "orcastra.env").write_text("VAULT_TOKEN=\n")
    bootstrap = load("bao_bootstrap")
    monkeypatch.setattr(bootstrap, "call", lambda *_a, **_k: (200, {"initialized": True, "sealed": False}))
    with pytest.raises(SystemExit, match="its key"):
        bootstrap.main([])
    (tmp_path / "orcastra.env").write_text("VAULT_TOKEN=root\n")
    assert bootstrap.main([]) == 0, "a key moved off the host is respected"


def test_nothing_is_set_up_before_openbao_is_ready_for_it(tmp_path, monkeypatch) -> None:
    """Right after unsealing it answers, and has no mounts yet."""
    monkeypatch.setenv("SNAP_COMMON", str(tmp_path))
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "openbao-init.json").write_text('{"unseal_keys_b64": ["k"], "root_token": "root"}')
    (tmp_path / "orcastra.env").write_text("VAULT_TOKEN=\n")
    bootstrap = load("bao_bootstrap")
    asked, health = [], iter([503, 429, 200])

    def call(method, path, **_):
        asked.append(path)
        if path == "sys/health":
            return next(health), {}
        if path == "sys/seal-status":
            return 200, {"initialized": True, "sealed": True}
        if path == "sys/mounts":
            return 200, {"data": {"secret/": {}, "pki_int/": {}}}
        return 200, {"sealed": False, "data": {"certificate": "ca"}}

    monkeypatch.setattr(bootstrap, "call", call)
    monkeypatch.setattr(bootstrap.time, "sleep", lambda _s: None)
    assert bootstrap.main([]) == 0
    assert asked.index("sys/unseal") < asked.index("sys/health") and asked.count("sys/health") == 3
    assert max(i for i, path in enumerate(asked) if path == "sys/health") < asked.index("sys/mounts")
    assert "VAULT_TOKEN=root" in (tmp_path / "orcastra.env").read_text()


FAKE_BAO = """#!/usr/bin/env python3
import http.server, json, os, re, signal, socketserver, sys, time
text = open(sys.argv[3]).read()
data = re.search(r'path += "(.*)"', text)[1]
if 'listener "tcp"' in text:
    open(os.environ["LOG"], "a").write("port\\n"); sys.exit(0)
made, half = os.path.join(data, "made"), os.path.join(data, "half")
open(os.path.join(data, "vault.db"), "a").write("as OpenBao does before it is initialised")
class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        self.answer(200, {"initialized": os.path.exists(made), "sealed": True})
    def do_POST(self):
        if os.path.exists(half):
            return self.answer(400, {"errors": ["cluster already has state"]})
        open(half, "w")
        if os.environ.get("CUT") == "before":
            os.killpg(0, signal.SIGKILL)
        open(made, "w"); os.unlink(half)
        if os.environ.get("CUT") == "after":
            os.killpg(0, signal.SIGKILL)
        self.answer(200, {"keys_base64": ["key"], "root_token": "root"})
    def address_string(self): return "socket"
    def log_message(self, *_): pass
class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer): daemon_threads = True
Server(re.search(r'address = "(.*)"', text)[1], Handler).serve_forever()
"""


@pytest.fixture
def launcher(tmp_path):
    """run-openbao itself, with a stand-in for OpenBao that keeps its state where OpenBao does."""
    snap, data = tmp_path / "snap", tmp_path / "c"
    (snap / "bin").mkdir(parents=True)
    data.mkdir()
    for name in ("common.sh", "run-openbao", "bao_bootstrap.py", "internal.py"):
        shutil.copy(BIN / name, snap / "bin" / name)
    (snap / "bin" / "bao").write_text(FAKE_BAO)
    (snap / "bin" / "bao").chmod(0o755)
    (snap / "bin" / "python3").symlink_to(sys.executable)
    (data / "orcastra.env").write_text("VAULT_TOKEN=\n")

    def start(**extra: str) -> subprocess.CompletedProcess:
        env = {"PATH": os.environ["PATH"], "SNAP": str(snap), "SNAP_COMMON": str(data), "SNAP_INSTANCE_NAME": "orcastra",
               "LOG": str(tmp_path / "log"), **extra}
        (tmp_path / "log").write_text("")
        done = subprocess.run(["bash", str(snap / "bin" / "run-openbao")], env=env, capture_output=True, text=True, timeout=50,
                              start_new_session=True)
        done.port = "port" in (tmp_path / "log").read_text()
        return done

    start.data = data
    if os.geteuid() != 0:
        (data / "run").mkdir()
        (data / "secrets").mkdir()
    return start


def key(launcher) -> bool:
    return (launcher.data / "secrets" / "openbao-init.json").exists()


def test_a_first_start_ends_with_an_open_port_and_a_key(launcher) -> None:
    done = launcher()
    assert done.port and key(launcher), done.stderr
    assert not list((launcher.data / "run").glob("bao.*"))


@pytest.mark.parametrize("cut", ["before", "after"])
def test_a_first_start_the_power_cut_off_is_made_again(launcher, cut: str) -> None:
    assert launcher(CUT=cut).returncode < 0
    assert not key(launcher)
    done = launcher()
    assert done.port and key(launcher), done.stderr


def test_what_a_cut_off_start_left_is_gone_even_when_the_power_goes_again(launcher) -> None:
    assert launcher(CUT="after").returncode < 0
    text = (launcher.data.parent / "snap" / "bin" / "run-openbao").read_text()
    assert re.search(r'mv [^\n]*"\$STORE" "\$CUT_OFF"', text), "out of the way in one step, before it is deleted"
    leftover = launcher.data / "openbao" / ".cut-off"
    (leftover / "raft").mkdir(parents=True)
    assert launcher().port and not leftover.exists()


def test_a_store_with_a_key_is_never_deleted(launcher) -> None:
    assert launcher().port
    store = launcher.data / "openbao" / "data"
    (store / ".first").touch()  # cut off between the key on the disk and the end of the first start
    (store / "mine").touch()
    assert launcher().port and (store / "mine").exists()
    (launcher.data / "secrets" / "openbao-init.json").unlink()  # moved off the host
    (launcher.data / "orcastra.env").write_text("VAULT_TOKEN=root\n")
    (store / ".first").touch()
    assert launcher().port and (store / "mine").exists()


@pytest.mark.parametrize("left", [[], [".ours"]])
def test_the_port_stays_closed_over_an_empty_store_that_replaced_ours(launcher, left: list[str]) -> None:
    assert launcher().port
    store = launcher.data / "openbao" / "data"
    shutil.rmtree(store)
    for name in left:  # rm -rf data/* leaves what is hidden
        store.mkdir()
        (store / name).touch()
    for _ in range(3):
        done = launcher()
        assert done.returncode == 1 and not done.port
        assert "Restore a backup" in done.stderr


def test_the_socket_fits_where_the_snap_puts_it() -> None:
    assert len("/var/snap/orcastra/common/run/bao.XXXXXX/s") < 108
