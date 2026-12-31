"""The first start of OpenBao: whoever initialises a store owns it, so nobody else may get the chance."""

import http.server
import json
import os
import re
import socketserver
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
    assert first(store) == 0, "the next start finds it as it is"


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
    with pytest.raises(SystemExit, match="key"):
        bootstrap.main([])
    (tmp_path / "orcastra.env").write_text("VAULT_TOKEN=root\n")
    assert bootstrap.main([]) == 0, "a key moved off the host is respected"


def test_the_port_opens_after_the_first_start_is_over() -> None:
    launcher = (BIN / "run-openbao").read_text()
    private, port = launcher.index('listener \\"unix\\"'), launcher.index('listener \\"tcp\\"')
    assert private < port and launcher.index("bao_bootstrap.py") < launcher.index("exec ")
    assert re.search(r'mktemp -d "\$RUN_DIR/', launcher), "a folder only root can enter"


def test_the_socket_fits_where_the_snap_puts_it() -> None:
    assert len("/var/snap/orcastra/common/run/bao.XXXXXX/s") < 108 and os.name == "posix" and Path(BIN).is_dir()
