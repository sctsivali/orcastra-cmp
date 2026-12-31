"""REDIS_URL may name a Unix socket: the shared client has to connect there too."""

import socketserver
import threading

import pytest

pytest.importorskip("redis")

from app.core import redis_guard  # noqa: E402


class _Redis(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        while line := self.rfile.readline():
            words = []
            for _ in range(int(line[1:])):
                self.rfile.readline()
                words.append(self.rfile.readline().strip().upper())
            self.server.seen.append(words)
            self.wfile.write(b"+PONG\r\n" if words[0] == b"PING" else b"+OK\r\n")


@pytest.fixture
def server(tmp_path):
    with socketserver.ThreadingUnixStreamServer(str(tmp_path / "redis.sock"), _Redis) as running:
        running.seen, running.daemon_threads = [], True
        threading.Thread(target=running.serve_forever, daemon=True).start()
        yield running
        running.shutdown()


def test_it_connects_and_signs_in(server) -> None:
    client = redis_guard.connect(f"unix://:s3cret@{server.server_address}?db=0")
    assert client.ping() is True
    assert any(b"AUTH" in words and b"S3CRET" in words for words in server.seen)


def test_a_tcp_address_still_asks_for_keepalive() -> None:
    client = redis_guard.connect("redis://127.0.0.1:1/0")
    pool = client.unskipped.connection_pool if hasattr(client, "unskipped") else client.connection_pool
    assert pool.connection_kwargs.get("socket_keepalive") is True
