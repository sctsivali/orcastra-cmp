"""The guest read behind `instance.credentials`: one regular file, over a pinned session, bounded.

Driven through `read_guest_file` with the real worker pool and a fake cluster. The cluster's answers
are the shapes LXD gives (`X-LXD-type`, 404 for a missing path, an error naming the VM agent), and
nothing from the guest reaches a log line or an error body.
"""

import logging
import time
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException
from pylxd.exceptions import LXDAPIException, NotFound

from app.services import lxd_service as lxd_service_module
from app.services import lxd_ws
from app.services.instance_credentials import cooldown, reader

SECRET = b"ADMIN_PASSWORD=never-in-a-log\n"


class _Raw:
    """urllib3's response body as the reader uses it: one socket read per `read1`."""

    def __init__(self, payload: bytes, step: int, delay: float) -> None:
        self._payload, self._step, self._delay, self._at = payload, step, delay, 0
        self.reads = 0

    def read1(self, amt: int, decode_content: bool = False) -> bytes:
        assert decode_content is True
        if self._delay:
            time.sleep(self._delay)
        self.reads += 1
        piece = self._payload[self._at:self._at + min(amt, self._step)]
        self._at += len(piece)
        return piece


class _Response:
    def __init__(self, status: int = 200, body: Any = None, headers: Optional[Dict[str, str]] = None,
                 payload: bytes = b"", error: str = "", step: int = 4096, delay: float = 0.0,
                 header_delay: float = 0.0) -> None:
        self.status_code = status
        self.header_delay = header_delay
        self._body = body
        self.headers = headers or {}
        self._payload = payload
        self._error = error
        self.closed = False
        self.raw = _Raw(payload, step, delay)

    def json(self) -> Any:
        if self._error:
            return {"type": "error", "error": self._error, "error_code": self.status_code}
        return self._body

    def close(self) -> None:
        self.closed = True


class _Node:
    def __init__(self, cluster: "_Cluster", name: str) -> None:
        self.cluster, self.name = cluster, name

    def get(self, **kwargs: Any) -> _Response:
        self.cluster.calls.append(("instance", self.name, kwargs.get("timeout")))
        if self.cluster.instance_error is not None:
            raise self.cluster.instance_error
        if self.name not in self.cluster.instances:
            raise NotFound(_Response(404, error="Instance not found"))
        code, status = self.cluster.instances[self.name]
        return _Response(body={"metadata": {"status_code": code, "status": status, "type": "container"}})

    @property
    def files(self) -> "_Files":
        return _Files(self.cluster)


class _Files:
    def __init__(self, cluster: "_Cluster") -> None:
        self.cluster = cluster

    def get(self, params: Dict[str, str], is_api: bool, stream: bool, timeout: Any) -> _Response:
        self.cluster.calls.append(("file", params["path"], timeout))
        assert is_api is False and stream is True, "the body is the file, read as it streams"
        answer = self.cluster.file
        if isinstance(answer, Exception):
            raise answer
        self.cluster.last = answer
        if answer.header_delay:
            time.sleep(answer.header_delay)
        return answer


class _Instances:
    def __init__(self, cluster: "_Cluster") -> None:
        self.cluster = cluster

    def __getitem__(self, name: str) -> _Node:
        return _Node(self.cluster, name)


class _Cluster:
    def __init__(self) -> None:
        self.instances = {"web-1": (103, "Running"), "off-1": (102, "Stopped")}
        self.file: Any = _Response(headers={"X-LXD-type": "file"}, payload=SECRET)
        self.instance_error: Optional[Exception] = None
        self.pin = "ab" * 32
        self.reachable = True
        self.calls: List[Any] = []
        self.last: Optional[_Response] = None
        self.api = type("Api", (), {})()
        self.api.instances = _Instances(self)


@pytest.fixture(autouse=True)
def _no_cooldowns(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(cooldown, "_shared_store", lambda: None)
    cooldown.forget_local()
    yield
    cooldown.forget_local()


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> _Cluster:
    c = _Cluster()

    class _Manager:
        def get_project_client(self, cluster_id: str, project: str, timeout: Any) -> Any:
            c.calls.append(("client", project, timeout))
            return c if c.reachable else None

    class _Service:
        connection_manager = _Manager()

    monkeypatch.setattr(lxd_ws, "lxd_client", lambda host: object() if c.reachable else None)
    monkeypatch.setattr(lxd_ws, "connection_pin", lambda host: c.pin)
    monkeypatch.setattr(lxd_service_module, "get_lxd_service", lambda: _Service())
    return c


async def read(instance: str = "web-1") -> reader.GuestFile:
    return await reader.read_guest_file("lab-1", "tenant-a", instance, "/root/.app-credentials.env")


async def test_a_regular_file_is_read_whole_over_a_project_scoped_client(cluster: _Cluster) -> None:
    found = await read()
    assert (found.state, found.payload) == (reader.PRESENT, SECRET)
    assert ("client", "tenant-a", (3, 10)) in cluster.calls
    assert ("file", "/root/.app-credentials.env", (3, 10)) in cluster.calls
    assert cluster.last is not None and cluster.last.closed
    assert SECRET.decode() not in repr(found)


async def test_nothing_is_sent_to_a_cluster_whose_certificate_is_not_pinned(cluster: _Cluster) -> None:
    cluster.pin = ""
    with pytest.raises(HTTPException) as refused:
        await read()
    assert refused.value.status_code == 503 and refused.value.detail["code"] == "cluster_not_pinned"
    assert not [c for c in cluster.calls if c[0] == "file"]


async def test_an_unreachable_cluster_is_503(cluster: _Cluster) -> None:
    cluster.reachable = False
    with pytest.raises(HTTPException) as refused:
        await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (503, "cluster_unreachable")


async def test_a_missing_instance_is_404(cluster: _Cluster) -> None:
    with pytest.raises(HTTPException) as refused:
        await read("gone-1")
    assert (refused.value.status_code, refused.value.detail["code"]) == (404, "instance_not_found")


async def test_a_stopped_instance_is_not_read(cluster: _Cluster) -> None:
    found = await read("off-1")
    assert (found.state, found.instance_status) == (reader.NOT_RUNNING, "Stopped")
    assert not [c for c in cluster.calls if c[0] == "file"]


async def test_a_path_not_written_yet_is_absent(cluster: _Cluster) -> None:
    cluster.file = NotFound(_Response(404, error="Not found"))
    assert (await read()).state == reader.ABSENT


async def test_a_vm_whose_agent_is_not_up_is_not_ready(cluster: _Cluster) -> None:
    cluster.file = LXDAPIException(_Response(500, error="VM agent isn't currently running"))
    assert (await read()).state == reader.AGENT_UNAVAILABLE


@pytest.mark.parametrize("kind, reason", [("symlink", "symlink"), ("directory", "not_a_file")])
async def test_only_a_regular_file_is_read(cluster: _Cluster, kind: str, reason: str) -> None:
    cluster.file = _Response(headers={"X-LXD-type": kind}, payload=b"/etc/shadow")
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == reason
    assert cluster.last is not None and cluster.last.closed


@pytest.mark.parametrize("path", ["/opt/app/creds.fifo", "/dev/null"])
async def test_a_special_file_the_daemon_will_not_transfer_is_not_a_file(cluster: _Cluster, path: str) -> None:
    # What LXD 5.21 and 6.x answer for a FIFO, a socket or a device: refused up front, never opened.
    cluster.file = LXDAPIException(_Response(400, error=f'Cannot transfer special file "{path}" in instance "web-1"'))
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == "not_a_file"
    assert cooldown.seconds_left("lab-1", "tenant-a", "web-1") == 0  # a fixable source, not a slow guest


async def test_a_file_larger_than_a_credentials_file_is_refused_without_reading_it_all(cluster: _Cluster) -> None:
    cluster.file = _Response(headers={"X-LXD-type": "file"}, payload=b"x" * (reader.MAX_FILE_BYTES + 1))
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == "too_large"

    cluster.file = _Response(headers={"X-LXD-type": "file"}, payload=b"x" * reader.MAX_FILE_BYTES)
    assert len((await read()).payload) == reader.MAX_FILE_BYTES


async def test_another_cluster_error_is_502_without_its_text(cluster: _Cluster, caplog: pytest.LogCaptureFixture) -> None:
    cluster.file = LXDAPIException(_Response(500, error="open /root/.app-credentials.env: input/output error"))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(HTTPException) as refused:
            await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (502, "guest_read_failed")
    assert ".app-credentials" not in str(refused.value.detail) and "input/output" not in caplog.text


async def test_an_unexpected_failure_is_reported_by_type_only(cluster: _Cluster, caplog: pytest.LogCaptureFixture) -> None:
    class ReadTimeout(Exception):
        pass

    cluster.file = ReadTimeout(SECRET.decode())
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(HTTPException) as refused:
            await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (504, "guest_timeout")
    assert "never-in-a-log" not in caplog.text

    cluster.file = RuntimeError(SECRET.decode())
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(HTTPException) as refused:
            await read()
    assert refused.value.status_code == 503 and "never-in-a-log" not in caplog.text


@pytest.mark.parametrize("headers", [{}, {"X-LXD-type": ""}, {"X-Other": "file"}])
async def test_a_daemon_that_does_not_say_it_is_a_file_is_not_read(cluster: _Cluster, headers: Dict[str, str]) -> None:
    cluster.file = _Response(headers=headers, payload=SECRET)
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == "not_a_file"
    assert cluster.last is not None and cluster.last.closed and cluster.last.raw.reads == 0


@pytest.mark.parametrize("kind, outcome", [("file", reader.PRESENT), ("symlink", "symlink"), ("directory", "not_a_file")])
async def test_incus_names_the_type_in_its_own_header(cluster: _Cluster, kind: str, outcome: str) -> None:
    cluster.file = _Response(headers={"X-Incus-type": kind}, payload=SECRET)
    if outcome == reader.PRESENT:
        assert (await read()).payload == SECRET
        return
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == outcome


async def test_a_file_dripped_slower_than_the_deadline_is_cut_and_the_instance_rests(
    cluster: _Cluster, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reader, "_READ_DEADLINE", 0.05)
    cluster.file = _Response(headers={"X-LXD-type": "file"}, payload=SECRET, step=1, delay=0.02)
    with pytest.raises(HTTPException) as refused:
        await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (504, "guest_timeout")
    assert refused.value.headers == {"Retry-After": str(cooldown.COOLDOWN_SECONDS)}
    assert cluster.last is not None and cluster.last.closed
    assert cluster.last.raw.reads < len(SECRET)

    # The next poll is refused before anything reaches the cluster.
    before = len(cluster.calls)
    with pytest.raises(HTTPException) as resting:
        await read()
    assert (resting.value.status_code, resting.value.detail["code"]) == (503, "guest_cooling_down")
    assert 0 < int(resting.value.headers["Retry-After"]) <= cooldown.COOLDOWN_SECONDS
    assert len(cluster.calls) == before
    # Another instance is not held back by it.
    assert (await read("off-1")).state == reader.NOT_RUNNING


async def test_the_deadline_counts_from_the_request_not_from_the_headers(
    cluster: _Cluster, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Live on an Incus VM: the agent sends its headers with the first 32 KiB chunk, so a guest that
    # waits nearly a socket timeout before answering and then drips the rest kept a worker for
    # that wait plus the whole deadline (200 after 18 s). The deadline is the request's.
    monkeypatch.setattr(reader, "_READ_DEADLINE", 0.2)
    cluster.file = _Response(headers={"X-LXD-type": "file"}, payload=SECRET, step=4, delay=0.02, header_delay=0.15)
    with pytest.raises(HTTPException) as refused:
        await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (504, "guest_timeout")
    assert cluster.last is not None and cluster.last.closed


async def test_a_daemon_that_never_sends_headers_rests_the_instance(cluster: _Cluster) -> None:
    class ReadTimeout(Exception):
        pass

    cluster.file = ReadTimeout("read timed out")
    with pytest.raises(HTTPException):
        await read()
    with pytest.raises(HTTPException) as resting:
        await read()
    assert resting.value.detail["code"] == "guest_cooling_down"


def test_reads_run_on_their_own_pool_not_the_shared_exec_pool() -> None:
    from app.services.lxd.proxy import exec_executor

    assert reader._executor is not exec_executor
    assert reader._executor._thread_name_prefix == "instance_credentials"


# ── what Incus answers, as seen live on Incus 7.7 ────────────────────────────────────────────────

async def test_a_special_file_incus_refuses_in_a_container_is_not_a_file(cluster: _Cluster) -> None:
    # Incus answers a container's FIFO or socket with a bare 403 "Forbidden", where LXD sends 400.
    cluster.file = LXDAPIException(_Response(403, error="Forbidden"))
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == "not_a_file"


async def test_a_socket_an_incus_vm_agent_cannot_open_is_not_a_file(cluster: _Cluster) -> None:
    cluster.file = LXDAPIException(_Response(
        500, error='sftp: "open /opt/app/creds.sock: no such device or address" (SSH_FX_FAILURE)',
    ))
    with pytest.raises(reader.FileUnreadable) as refused:
        await read()
    assert refused.value.reason == "not_a_file"


async def test_a_403_that_is_not_the_bare_refusal_is_not_read_as_a_special_file(cluster: _Cluster) -> None:
    cluster.file = LXDAPIException(_Response(403, error="not authorized"))
    with pytest.raises(HTTPException) as refused:
        await read()
    assert refused.value.detail["code"] == "guest_read_failed"


async def test_a_file_the_guest_never_opens_rests_the_instance_as_a_slow_guest(cluster: _Cluster) -> None:
    # A FIFO in an Incus VM: the agent blocks opening it and the socket read times out. requests
    # reports that as a ConnectionError wrapping urllib3's ReadTimeoutError, not as a Timeout.
    import requests
    from urllib3.exceptions import MaxRetryError, ReadTimeoutError

    timeout = ReadTimeoutError(None, "/1.0/instances/web-1/files", "Read timed out. (read timeout=10)")
    cluster.file = requests.exceptions.ConnectionError(MaxRetryError(None, "/1.0/instances/web-1/files", timeout))
    with pytest.raises(HTTPException) as refused:
        await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (504, "guest_timeout")
    assert cooldown.seconds_left("lab-1", "tenant-a", "web-1") > 0


async def test_a_refused_connection_is_still_the_cluster_not_the_guest(cluster: _Cluster) -> None:
    import requests

    cluster.file = requests.exceptions.ConnectionError("Connection refused")
    with pytest.raises(HTTPException) as refused:
        await read()
    assert refused.value.detail["code"] == "cluster_unreachable"
    assert cooldown.seconds_left("lab-1", "tenant-a", "web-1") == 0


async def test_a_daemon_slow_to_describe_the_instance_is_the_cluster_not_the_guest(cluster: _Cluster) -> None:
    # The instance lookup comes before the guest is asked anything, so its timeout is the
    # cluster's: no rest for an instance the guest never had a chance to answer for.
    import requests
    from urllib3.exceptions import MaxRetryError, ReadTimeoutError

    timeout = ReadTimeoutError(None, "/1.0/instances/web-1", "Read timed out. (read timeout=10)")
    cluster.instance_error = requests.exceptions.ConnectionError(MaxRetryError(None, "/1.0/instances/web-1", timeout))
    with pytest.raises(HTTPException) as refused:
        await read()
    assert (refused.value.status_code, refused.value.detail["code"]) == (503, "cluster_unreachable")
    assert cooldown.seconds_left("lab-1", "tenant-a", "web-1") == 0


async def test_a_device_error_from_the_daemon_itself_is_not_read_as_a_special_file(cluster: _Cluster) -> None:
    # The agent's socket refusal is a 500; the same words in any other answer (a host storage
    # device gone missing) are the cluster's fault, not the source's path.
    cluster.file = LXDAPIException(_Response(502, error="open /dev/zvol/default/x: no such device or address"))
    with pytest.raises(HTTPException) as refused:
        await read()
    assert refused.value.detail["code"] == "guest_read_failed"


async def test_a_special_file_refusal_is_logged_by_status(cluster: _Cluster, caplog: pytest.LogCaptureFixture) -> None:
    cluster.file = LXDAPIException(_Response(403, error="Forbidden"))
    with caplog.at_level(logging.INFO):
        with pytest.raises(reader.FileUnreadable):
            await read()
    assert "status 403" in caplog.text and "/opt" not in caplog.text
