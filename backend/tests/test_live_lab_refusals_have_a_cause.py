"""Answers a real daemon gave that a polite stand-in never does."""

import logging
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import requests
from fastapi import HTTPException
from pylxd.exceptions import LXDAPIException

from app.core.lxd_errors import audit_error_code, cluster_call_error
from app.routers import permissions, storage_volumes
from app.services.lxd_service import LXDOperationError


def _refusal(status: int) -> LXDAPIException:
    return LXDAPIException(SimpleNamespace(status_code=status, json=lambda: {"error": "Not Found"}, text="Not Found"))


def _wrapped(cause: Exception) -> LXDOperationError:
    try:
        try:
            raise cause
        except Exception as failure:
            raise LXDOperationError(f"Could not get cluster resources: {failure}")
    except LXDOperationError as wrapped:
        return wrapped


@pytest.mark.parametrize(
    "cause,status,code",
    [
        (requests.exceptions.ConnectionError("pool(host='192.0.2.10', port=8443)"), 503, "UNREACHABLE"),
        (requests.exceptions.ReadTimeout("pool(host='192.0.2.10', port=8443)"), 504, "LXD_TIMEOUT"),
        (KeyError("cpu"), 500, "LXDOperationError"),
    ],
)
def test_a_wrapped_transport_failure_is_the_clusters_and_not_ours(caplog, cause, status, code) -> None:
    failure = _wrapped(cause)
    with caplog.at_level(logging.WARNING):
        answer = cluster_call_error(
            logging.getLogger("t"), failure, host="c1", action="reading", noun="Server", name="c1"
        )
    assert (answer.status_code, audit_error_code(failure)) == (status, code)
    assert "192.0.2.10" not in str(answer.detail)
    assert any(r.levelno == logging.ERROR for r in caplog.records) is (status == 500)


def test_a_daemon_refusal_met_after_a_dropped_call_stays_a_refusal() -> None:
    try:
        try:
            raise requests.exceptions.ConnectionError("dropped")
        except Exception:
            raise _refusal(404)
    except LXDAPIException as refusal:
        assert audit_error_code(refusal) not in ("UNREACHABLE", "LXD_TIMEOUT")


@pytest.mark.parametrize("held_as,asked", [("tls", None), ("oidc", None), ("oidc", "oidc")])
def test_an_identity_is_read_under_its_auth_method(held_as, asked) -> None:
    calls: List[str] = []

    class Node:
        def __init__(self, path: str) -> None:
            self.path = path

        def __getitem__(self, name: str) -> "Node":
            return Node(f"{self.path}/{name}")

        def get(self, **_kwargs: Any) -> Any:
            calls.append(self.path)
            if self.path != f"auth/identities/{held_as}/someone":
                raise _refusal(404)
            return SimpleNamespace(status_code=200, json=lambda: {"metadata": {"id": "someone"}})

    client = SimpleNamespace(api={"auth": Node("auth")})
    assert permissions._identity_record(client, "someone", asked)["id"] == "someone"
    assert calls[-1] == f"auth/identities/{held_as}/someone"


def test_an_identity_no_method_holds_is_missing_and_a_fault_is_not() -> None:
    def client(status: int) -> Any:
        node: Any = SimpleNamespace()

        class Node:
            def __getitem__(self, _name: str) -> "Node":
                return self

            def get(self, **_kwargs: Any) -> Any:
                raise _refusal(status)

        node.api = {"auth": Node()}
        return node

    with pytest.raises(HTTPException) as missing:
        permissions._identity_record(client(404), "nobody", None)
    assert missing.value.status_code == 404
    with pytest.raises(LXDAPIException):
        permissions._identity_record(client(500), "nobody", None)


@pytest.mark.parametrize(
    "asked,sent",
    [
        ({"size": "96MiB"}, {"size": "96MiB", "volatile.uuid": "u-1"}),
        ({}, {"volatile.uuid": "u-1"}),
        ({"volatile.uuid": "mine"}, {"volatile.uuid": "mine"}),
        (None, {"size": "64MiB", "volatile.uuid": "u-1"}),
    ],
)
def test_an_edited_volume_keeps_the_keys_only_the_daemon_may_set(asked, sent) -> None:
    current: Dict[str, str] = {"size": "64MiB", "volatile.uuid": "u-1"}
    assert storage_volumes._config_to_send(asked, current) == sent
