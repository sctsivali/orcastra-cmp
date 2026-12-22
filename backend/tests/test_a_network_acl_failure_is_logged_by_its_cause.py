"""A network ACL call that fails is answered and logged by its cause.

A missing ACL is an ordinary 404: harness teardown and a second delete from another tab both meet
it, so it is no fault. The daemon refusing a write (a bad rule, a stale ETag, a name in use) is
the caller's to fix and logs WARNING. A cluster that is down or slow answers 503 or 504 and logs
WARNING. Only a failure inside this service logs ERROR, with the traceback that makes it
diagnosable. Before, every one of them logged ERROR, and the detail read of an ACL answered
"not found" for a cluster that was merely unreachable.

An edit is audited like a create and a delete, whether it lands or is refused.
"""

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest
import requests.exceptions as requests_exc
import urllib3.exceptions as urllib3_exc
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pylxd import exceptions as pylxd_exceptions
from urllib3.exceptions import MaxRetryError

from app.services import write_audit
from app.core.dependencies import check_read_only_mode
from app.core.org_scope import org_scope_dependency
from app.core.rbac import get_current_user
from app.routers import network_acls as acls_module
from app.services.lxd_service import get_lxd_service

ACL = {"name": "qaacl", "description": "before", "ingress": [], "egress": [],
       "config": {}, "used_by": [], "project": "default"}


class _Response:
    def __init__(self, body: Dict[str, Any], status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code
        self.headers = {"ETag": '"abc"'}

    def json(self) -> Dict[str, Any]:
        return self._body


def _refused(status: int, text: str) -> Callable[..., Any]:
    def _answer(*_a: Any, **_k: Any) -> Any:
        raise pylxd_exceptions.LXDAPIException(
            SimpleNamespace(status_code=status, json=lambda: {"error": text}, text=text)
        )
    return _answer


def _raising(exc: Exception) -> Callable[..., Any]:
    def _answer(*_a: Any, **_k: Any) -> Any:
        raise exc
    return _answer


def _connect_refused() -> Exception:
    return requests_exc.ConnectionError(
        MaxRetryError(None, "/1.0/network-acls/qaacl",
                      reason=urllib3_exc.NewConnectionError(None, "Connection refused")),
        "HTTPSConnectionPool(host='192.0.2.10', port=8443): Max retries exceeded",
    )


def _read_timeout() -> Exception:
    return requests_exc.ConnectionError(
        MaxRetryError(None, "/1.0/network-acls/qaacl",
                      reason=urllib3_exc.ReadTimeoutError(None, "u", "Read timed out.")),
    )


@asynccontextmanager
async def _no_configuration_lock(_db: Any, _host: str, **_kwargs):
    yield


async def _no_fence(**_kwargs: Any) -> None:
    return None


async def _any_default_write(*_args: Any, **_kwargs: Any) -> None:
    return None


def _sync() -> _Response:
    return _Response({"type": "sync", "status": "Success", "status_code": 200, "metadata": {}})


def _app(
    monkeypatch: pytest.MonkeyPatch,
    *,
    get: Optional[Callable[..., Any]] = None,
    post: Optional[Callable[..., Any]] = None,
    put: Optional[Callable[..., Any]] = None,
    delete: Optional[Callable[..., Any]] = None,
) -> "tuple[TestClient, List[Dict[str, Any]]]":
    audits: List[Dict[str, Any]] = []

    class _Acl:
        def get(self, params=None, timeout=None):
            return get() if get else _Response({"type": "sync", "metadata": dict(ACL)})

        def put(self, **kwargs):
            return put() if put else _sync()

        def delete(self, **kwargs):
            return delete() if delete else _sync()

    class _Acls:
        def __getitem__(self, name):
            return _Acl()

        def post(self, **kwargs):
            return post() if post else _sync()

    class _Api:
        def __getitem__(self, key):
            return {"network-acls": _Acls()}[key]

    client = SimpleNamespace(api=_Api())
    svc = SimpleNamespace(connection_manager=SimpleNamespace(get_client=lambda host: client))
    monkeypatch.setattr(acls_module, "require_client", lambda c, host: c)
    monkeypatch.setattr(acls_module, "resolve_owner", lambda c, kind, project: "default")
    monkeypatch.setattr(acls_module, "project_is_visible", lambda host, project: True)
    monkeypatch.setattr(acls_module, "verify_cluster_access", lambda host: None, raising=False)
    monkeypatch.setattr(acls_module, "serialize_cluster_configuration", _no_configuration_lock)
    monkeypatch.setattr(acls_module, "verify_default_project_write", _any_default_write)
    monkeypatch.setattr(acls_module, "assert_project_not_migration_fenced", _no_fence)
    monkeypatch.setattr(acls_module, "filter_visible_lxd_references", lambda host, refs: refs)
    monkeypatch.setattr(acls_module, "tenant_acl_active", lambda: False)
    monkeypatch.setattr(acls_module, "wait_for_lxd_operation", lambda *a, **k: None)
    monkeypatch.setattr(write_audit.get_activity_logger(), "log_activity", lambda **kw: audits.append(kw))
    monkeypatch.setattr(
        acls_module, "get_cache_manager",
        lambda: SimpleNamespace(invalidate_resource_cache=lambda *a, **k: None,
                                delete_pattern=lambda *a, **k: None),
        raising=False,
    )
    app = FastAPI()
    app.include_router(acls_module.router)
    app.dependency_overrides[get_lxd_service] = lambda: svc
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[org_scope_dependency] = lambda: None
    app.dependency_overrides[check_read_only_mode] = lambda: None
    return TestClient(app, raise_server_exceptions=False), audits


def _records(caplog: pytest.LogCaptureFixture, level: int) -> List[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == level and r.name.startswith("app.")]


# ---- the detail read ----------------------------------------------------------------------------


def test_a_missing_acl_is_a_404_and_no_fault(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, get=_refused(404, "Network ACL not found"))
    with caplog.at_level(logging.INFO):
        r = tc.get("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 404, r.text
    assert _records(caplog, logging.ERROR) == []
    assert _records(caplog, logging.WARNING) == [], "a missing ACL is an answer, not an incident"


def test_an_unreachable_cluster_is_a_503_not_a_missing_acl(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, get=_raising(_connect_refused()))
    with caplog.at_level(logging.INFO):
        r = tc.get("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 503, r.text
    assert "nuc1" in r.json()["detail"]
    assert "not found" not in r.text
    assert _records(caplog, logging.ERROR) == []
    assert len(_records(caplog, logging.WARNING)) == 1, "one line per failure"


def test_a_slow_cluster_is_a_504_not_a_missing_acl(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, get=_raising(_read_timeout()))
    with caplog.at_level(logging.INFO):
        r = tc.get("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 504, r.text
    assert _records(caplog, logging.ERROR) == []
    assert len(_records(caplog, logging.WARNING)) == 1, "one line per failure"


def test_a_fault_in_the_read_is_an_error_with_its_traceback(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, get=_raising(RuntimeError("bug in the handler")))
    with caplog.at_level(logging.INFO):
        r = tc.get("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 500, r.text
    errors = _records(caplog, logging.ERROR)
    assert errors and errors[0].exc_info, "a fault keeps its traceback"
    assert "bug in the handler" not in r.text


# ---- the writes ---------------------------------------------------------------------------------


def test_deleting_a_missing_acl_is_a_404_logged_as_a_refusal(monkeypatch, caplog) -> None:
    tc, audits = _app(monkeypatch, delete=_refused(404, "Network ACL not found"))
    with caplog.at_level(logging.INFO):
        r = tc.delete("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 404, r.text
    assert _records(caplog, logging.ERROR) == []
    assert _records(caplog, logging.WARNING), "a refused write still leaves a line"
    assert [a["result"] for a in audits if a["action"] == "network.acl.delete"] == ["failure"]


def test_a_create_the_daemon_refuses_is_a_warning(monkeypatch, caplog) -> None:
    tc, audits = _app(monkeypatch, post=_refused(409, "Network ACL already exists"))
    with caplog.at_level(logging.INFO):
        r = tc.post("/network-acls?host=nuc1", json={"name": "qaacl"})
    assert r.status_code == 409, r.text
    assert _records(caplog, logging.ERROR) == []
    assert [a["result"] for a in audits if a["action"] == "network.acl.create"] == ["failure"]


def test_a_stale_edit_is_a_412_logged_as_a_refusal(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, put=_refused(412, "ETag mismatch"))
    with caplog.at_level(logging.INFO):
        r = tc.put("/network-acls/qaacl?host=nuc1", json={"description": "after"},
                   headers={"If-Match": '"abc"'})
    assert r.status_code == 412, r.text
    assert _records(caplog, logging.ERROR) == []


def test_a_delete_on_an_unreachable_cluster_is_a_503_without_an_error(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, delete=_raising(_connect_refused()))
    with caplog.at_level(logging.INFO):
        r = tc.delete("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 503, r.text
    assert _records(caplog, logging.ERROR) == []


def test_a_fault_in_a_write_is_an_error_with_its_traceback(monkeypatch, caplog) -> None:
    tc, _ = _app(monkeypatch, delete=_raising(RuntimeError("bug in the handler")))
    with caplog.at_level(logging.INFO):
        r = tc.delete("/network-acls/qaacl?host=nuc1")
    assert r.status_code == 500, r.text
    errors = _records(caplog, logging.ERROR)
    assert errors and errors[0].exc_info


# ---- the edit's audit row -----------------------------------------------------------------------


def test_an_edit_that_lands_is_audited(monkeypatch) -> None:
    tc, audits = _app(monkeypatch)
    r = tc.put("/network-acls/qaacl?host=nuc1&project=default", json={"description": "after"},
               headers={"If-Match": '"abc"'})
    assert r.status_code == 200, r.text
    rows = [a for a in audits if a["action"] == "network.acl.update"]
    assert len(rows) == 1
    assert rows[0]["result"] == "success"
    assert rows[0]["target_id"] == "qaacl"
    assert rows[0]["target_host"] == "nuc1"
    assert rows[0]["target_project"] == "default"


@pytest.mark.parametrize(
    "answer,status,code",
    [
        (_refused(412, "ETag mismatch"), 412, "LXDAPIException"),
        (_raising(_connect_refused()), 503, "UNREACHABLE"),
        (_raising(_read_timeout()), 504, "LXD_TIMEOUT"),
    ],
    ids=["stale", "unreachable", "slow"],
)
def test_an_edit_that_fails_is_audited_with_its_cause(monkeypatch, answer, status, code) -> None:
    tc, audits = _app(monkeypatch, put=answer)
    r = tc.put("/network-acls/qaacl?host=nuc1", json={"description": "after"},
               headers={"If-Match": '"abc"'})
    assert r.status_code == status, r.text
    rows = [a for a in audits if a["action"] == "network.acl.update"]
    assert len(rows) == 1
    assert rows[0]["result"] == "failure"
    assert rows[0]["error_code"] == code
    assert "192.0.2.10" not in str(rows[0].get("error_message")), "the activity log names no address"
