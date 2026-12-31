"""An action on something that is already gone says so, instead of "internal error".

An operation finishes and LXD forgets it within seconds; an instance under a schedule, a key and a
cluster can be removed from another tab. The daemon's own answer, or Vault's 404, is on the
exception, so each of these is a 404 (or the daemon's refusal), while a slow or silent cluster keeps
its 503 or 504.
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import requests
import urllib3
from fastapi import HTTPException
from pylxd.exceptions import LXDAPIException, NotFound

from app.core import org_scope
from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.core.vault_client import VaultClientError
from app.routers import cluster_registration, lxd_operations, my_keys, snapshot_schedules
from app.services.lxd_cert_manager import LXDCertManagerError
from app.services.snapshots import schedule_runner
from tests._schedule_fakes import FakeSchedule
from tests.test_lxd_operation_authorization import HOST, OPERATION_ID, _instance_resources, _Operation, _test_client


def _daemon(status: int, text: str):
    response = SimpleNamespace(status_code=status, json=lambda: {"error": text}, text=text)
    return (NotFound if status == 404 else LXDAPIException)(response)


def _silent_after_sending():
    pool = SimpleNamespace(host="10.0.0.9", port=8443)
    late = urllib3.exceptions.ReadTimeoutError(pool, "/1.0/operations/op", "Read timed out")
    return requests.exceptions.ConnectionError(urllib3.exceptions.MaxRetryError(pool, "/1.0/operations/op", late))


# Operations.

def _operation_client(monkeypatch, failure: Exception, phase: str):
    client, *_ = _test_client(
        monkeypatch, _Operation(resources=_instance_resources()), visible_projects={HOST: {"mine"}}
    )

    async def io(call, **kwargs):
        if kwargs["label"].startswith(f"operations.{phase}"):
            raise failure
        return call()

    monkeypatch.setattr(lxd_operations, "run_blocking", io)
    return client


def _cancel(monkeypatch, failure):
    return _operation_client(monkeypatch, failure, "cancel").delete(f"/operations/{OPERATION_ID}?host={HOST}")


def _wait(monkeypatch, failure):
    return _operation_client(monkeypatch, failure, "wait").post(
        f"/operations/{OPERATION_ID}/wait?host={HOST}&timeout=2"
    )


@pytest.mark.parametrize("call", [_cancel, _wait])
def test_an_operation_that_already_ended_is_not_found(monkeypatch, call):
    response = call(monkeypatch, _daemon(404, "Operation not found"))

    assert response.status_code == 404
    assert response.json()["detail"] == "Operation not found"


def test_a_cancel_the_daemon_refuses_says_why(monkeypatch):
    response = _cancel(monkeypatch, _daemon(400, "Only running operations can be cancelled"))

    assert response.status_code == 400
    assert "Only running operations can be cancelled" in response.json()["detail"]


def test_a_cancel_the_cluster_never_confirmed_is_unknown_not_failed(monkeypatch):
    response = _cancel(monkeypatch, _silent_after_sending())

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "operation_cancel_outcome_unknown"
    assert "10.0.0.9" not in response.text


def test_a_wait_on_an_unreachable_cluster_is_unavailable(monkeypatch):
    response = _wait(monkeypatch, requests.exceptions.ConnectionError("HTTPSConnectionPool(host='10.0.0.9')"))

    assert response.status_code == 503
    assert "10.0.0.9" not in response.text


# Snapshot schedules.

class _Db:
    async def commit(self):
        raise AssertionError("nothing may be saved when the instance could not be read")

    refresh = commit


def _schedule(monkeypatch, verb: str, failure: Exception) -> HTTPException:
    schedule = FakeSchedule(state="paused")

    @asynccontextmanager
    async def no_guard(**_k):
        yield

    async def answer(value):
        return value

    async def read(*_a, **_k):
        raise failure

    monkeypatch.setattr(snapshot_schedules.svc, "get_owned", lambda *_a, **_k: answer(schedule))
    monkeypatch.setattr(snapshot_schedules, "_guard_schedule_mutation", no_guard)
    monkeypatch.setattr(snapshot_schedules, "_client", lambda *_a, **_k: answer(object()))
    monkeypatch.setattr(schedule_runner, "_blocking", read)
    for check in ("standing_authority_refusal", "paid_term_refusal", "default_view_only_refusal"):
        monkeypatch.setattr(snapshot_schedules.schedule_authority, check, lambda *_a, **_k: answer(None))
    user = SimpleNamespace(email=schedule.owner_email)
    token = org_scope._allowed_clusters_var.set(None)
    try:
        with pytest.raises(HTTPException) as caught:
            if verb == "edit":
                asyncio.run(snapshot_schedules.update_schedule(
                    body=object(), schedule_id=12, _=None, user=user, db=_Db(), lxd_service=object()))
            else:
                asyncio.run(snapshot_schedules.resume_schedule(12, None, user, _Db(), object()))
    finally:
        org_scope._allowed_clusters_var.reset(token)
    assert schedule.state == "paused", "a schedule was re-armed without reading the instance"
    return caught.value


@pytest.mark.parametrize("verb", ["edit", "resume"])
@pytest.mark.parametrize("failure, status", [
    (_daemon(404, "Instance not found"), 404),
    (BlockingTimeout("schedule[read]", 20), 504),
    (BlockingPoolFull("schedule[read]", 8), 503),
    (requests.exceptions.ConnectionError("HTTPSConnectionPool(host='10.0.0.9')"), 503),
])
def test_a_schedule_whose_instance_cannot_be_read_says_which_it_is(monkeypatch, verb, failure, status):
    refused = _schedule(monkeypatch, verb, failure)

    assert refused.status_code == status
    assert "10.0.0.9" not in str(refused.detail)


# Certificates and keys.

def _vault_says(status):
    try:
        try:
            raise VaultClientError("Vault read failed", status_code=status)
        except VaultClientError as e:
            raise LXDCertManagerError(f"Could not retrieve cluster info: {e}")
    except LXDCertManagerError as e:
        return e


def _regenerate(monkeypatch, failure) -> HTTPException:
    async def nothing(*_a, **_k):
        return None

    def info(_cluster_id):
        raise failure

    monkeypatch.setattr(cluster_registration, "verify_cluster_access", lambda *_a: None)
    monkeypatch.setattr(cluster_registration, "verify_whole_cluster_access", nothing)
    monkeypatch.setattr(cluster_registration, "spend_registration_budget", lambda *_a: None)
    monkeypatch.setattr(cluster_registration, "assert_cluster_not_migration_fenced", nothing)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(cluster_registration.regenerate_certificate(
            "gone", cert_manager=SimpleNamespace(get_cluster_info=info), db=None, _=None, _rbac=object()))
    return caught.value


def test_a_certificate_for_a_cluster_that_is_not_registered_is_not_found(monkeypatch):
    refused = _regenerate(monkeypatch, _vault_says(404))

    assert refused.status_code == 404
    assert refused.detail == "Cluster gone not found"


def test_an_unreadable_record_is_not_called_a_missing_cluster(monkeypatch):
    assert _regenerate(monkeypatch, _vault_says(503)).status_code == 500, "main.py answers it 503"


def test_a_key_deleted_from_another_tab_is_not_found(monkeypatch):
    rows = []

    class _Vault:
        def vault_read(self, _path, use_cache=True):
            raise VaultClientError("Vault read failed", status_code=404)

    monkeypatch.setattr(my_keys, "get_vault_keys_client", lambda: _Vault())
    monkeypatch.setattr(my_keys, "_authorize_key", lambda *_a: {"node": HOST})
    monkeypatch.setattr(my_keys.activity_logger, "log_activity", lambda **k: rows.append(k))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(my_keys.delete_key("key_1", lxd_service=object(), _=None, _rbac=SimpleNamespace(email="a@b.test"), db=None))

    assert caught.value.status_code == 404
    assert caught.value.detail == "Key not found"
    assert rows == [], "a key that is already gone is not a failed deletion"
