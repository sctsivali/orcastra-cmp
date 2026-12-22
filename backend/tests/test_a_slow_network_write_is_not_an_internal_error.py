"""A network read or write against a slow or unreachable cluster answers 504 or 503, never 500.

`main.py` replaces a 500's body with an opaque reference, so a cluster that merely runs out of
time would reach the operator as "Internal server error", with no host and no hint that the
write may still land. A create whose validation read times out on a slow link is the common
case.

The fakes raise the shape production produces: `connection.py` mounts `Retry(read=0)`, so a
read timeout on the pooled client arrives as a plain `requests.ConnectionError` wrapping
`MaxRetryError(ReadTimeoutError)`, never as `requests.ReadTimeout`.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import requests.exceptions as requests_exc
import urllib3.exceptions as urllib3_exc
from fastapi import FastAPI
from fastapi.testclient import TestClient
from urllib3.exceptions import MaxRetryError

from app.services import write_audit
from app.core.dependencies import check_read_only_mode
from app.core.org_scope import org_scope_dependency
from app.core.rbac import get_current_user
from app.routers import networks as networks_module
from app.services.lxd_service import get_lxd_service

HOST = "nuc1"


def _pooled_read_timeout() -> Exception:
    return requests_exc.ConnectionError(
        MaxRetryError(
            None,
            f"https://{HOST}:8443/1.0/networks?recursion=1&project=default",
            reason=urllib3_exc.ReadTimeoutError(None, "u", "Read timed out. (read timeout=25)"),
        )
    )


def _connect_refused() -> Exception:
    return requests_exc.ConnectionError(
        MaxRetryError(
            None,
            f"https://{HOST}:8443/1.0",
            reason=urllib3_exc.NewConnectionError(None, "Connection refused"),
        )
    )


@asynccontextmanager
async def _no_configuration_lock(_db, _host, **_kwargs):
    yield


class _FailingNetworks:
    """client.api.networks where every daemon call raises the given transport failure."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def post(self, *args, **kwargs):
        raise self._exc

    def get(self, *args, **kwargs):
        raise self._exc

    def __getitem__(self, _name: str):
        def fail(*args, **kwargs):
            raise self._exc

        return SimpleNamespace(get=fail, put=fail, patch=fail, delete=fail)


def _app(monkeypatch, exc: Exception):
    cleared: List[Any] = []
    client = SimpleNamespace(api=SimpleNamespace(networks=_FailingNetworks(exc)), networks=_FailingNetworks(exc))
    svc = SimpleNamespace(get_client_with_reconnect=lambda host: client)
    monkeypatch.setattr(networks_module, "_is_clustered", lambda c: False)
    monkeypatch.setattr(networks_module, "list_project_configs", lambda c: {})
    monkeypatch.setattr(networks_module, "resolve_owner", lambda c, kind, project: project or "default")
    monkeypatch.setattr(networks_module, "project_is_visible", lambda host, project: True)
    monkeypatch.setattr(networks_module, "_uplink_candidates", lambda c, host: {})
    monkeypatch.setattr(networks_module, "verify_cluster_access", lambda host: None)
    monkeypatch.setattr(networks_module, "serialize_cluster_configuration", _no_configuration_lock)
    monkeypatch.setattr(write_audit.get_activity_logger(), "log_activity", lambda **kw: None)
    monkeypatch.setattr(networks_module, "_invalidate_network_lists", lambda: cleared.append(True))
    app = FastAPI()
    app.include_router(networks_module.router)
    app.dependency_overrides[get_lxd_service] = lambda: svc
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[org_scope_dependency] = lambda: None
    app.dependency_overrides[check_read_only_mode] = lambda: None
    return TestClient(app, raise_server_exceptions=False), cleared


BRIDGE: Dict[str, Any] = {"name": "qanet1", "type": "bridge", "config": {"ipv4.address": "auto"}}


def _create(client):
    return client.post(f"/networks?host={HOST}", json=BRIDGE)


def _update(client):
    return client.put(f"/networks/qanet1?host={HOST}", json={"config": {"ipv4.nat": "true"}})


def _delete(client):
    return client.delete(f"/networks/qanet1?host={HOST}")


def _get(client):
    return client.get(f"/networks/qanet1?host={HOST}")


WRITES = [_create, _update, _delete]
ROUTES = [_get, *WRITES]


@pytest.mark.parametrize("call", ROUTES, ids=lambda f: f.__name__.strip("_"))
def test_a_slow_cluster_is_a_504_naming_the_host(monkeypatch, call) -> None:
    client, _ = _app(monkeypatch, _pooled_read_timeout())
    r = call(client)
    assert r.status_code == 504, r.text
    assert HOST in r.json()["detail"], "the operator has to be told which host ran out of time"


@pytest.mark.parametrize("call", ROUTES, ids=lambda f: f.__name__.strip("_"))
def test_an_unreachable_cluster_is_a_503(monkeypatch, call) -> None:
    client, _ = _app(monkeypatch, _connect_refused())
    assert call(client).status_code == 503


@pytest.mark.parametrize("call", WRITES, ids=lambda f: f.__name__.strip("_"))
def test_a_write_that_may_have_landed_says_so_and_clears_the_lists(monkeypatch, call) -> None:
    """The daemon may finish a write after the read budget ran out, so the lists must not keep
    serving the old answer until their TTL, and the operator is told to look before retrying."""
    client, cleared = _app(monkeypatch, _pooled_read_timeout())
    r = call(client)
    assert cleared, "the network and IPAM lists were left serving the answer from before the write"
    assert "re-check" in r.json()["detail"]


def test_a_transport_failure_behind_a_500_is_answered_as_unavailable() -> None:
    """Routes that turn any exception into a 500 still exist. The handler in main.py looks
    behind that 500, and a slow or unreachable upstream is answered 504 or 503 with a generic
    reason instead of "Internal server error"."""
    from fastapi import HTTPException

    from app.main import create_app

    app = create_app()

    def _blanket(exc: Exception):
        try:
            raise exc
        except Exception:
            raise HTTPException(status_code=500, detail="Could not do the thing")

    @app.get("/__qa_slow_upstream")
    async def slow():
        _blanket(_pooled_read_timeout())

    @app.get("/__qa_unreachable_upstream")
    async def unreachable():
        _blanket(_connect_refused())

    @app.get("/__qa_real_fault")
    async def real_fault():
        _blanket(ValueError("a bug"))

    @app.get("/__qa_hidden_cause")
    async def hidden():
        try:
            raise _connect_refused()
        except Exception:
            raise HTTPException(status_code=500, detail="Could not do the thing") from None

    client = TestClient(app)
    slow_answer = client.get("/__qa_slow_upstream")
    assert slow_answer.status_code == 504, slow_answer.text
    assert client.get("/__qa_unreachable_upstream").status_code == 503
    for answer in (slow_answer, client.get("/__qa_unreachable_upstream")):
        body = answer.json()
        assert "reference" in body
        assert HOST not in body["detail"] and "8443" not in body["detail"], "no upstream address reaches the client"
    # A real fault is still a 500 with an opaque body, and a cause the route chose to hide
    # stays hidden.
    assert client.get("/__qa_real_fault").status_code == 500
    assert client.get("/__qa_hidden_cause").status_code == 500


def test_an_unreachable_cluster_is_named_not_addressed() -> None:
    """The 503 names the cluster as the operator knows it; its address stays in the log."""
    from app.core.lxd_errors import lxd_transport_error

    exc = requests_exc.ConnectionError(
        "HTTPSConnectionPool(host='10.0.0.5', port=8443): Max retries exceeded with url: /1.0/networks "
        "(Caused by NewConnectionError('<urllib3.connection.HTTPSConnection object>: Failed to establish "
        "a new connection: [Errno 111] Connection refused'))"
    )
    error = lxd_transport_error(exc, "console-lab", "creating network qa-net")
    assert error.status_code == 503
    assert "console-lab" in error.detail
    assert "10.0.0.5" not in error.detail and "8443" not in error.detail
