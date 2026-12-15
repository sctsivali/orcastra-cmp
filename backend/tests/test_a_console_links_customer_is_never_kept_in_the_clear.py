# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""The customer a console link names is never kept in the clear in Redis.

The integration names its customer (an external id and an email) so the audit can say who a
console was for. That subject rode in the launch token, the console session (up to 4 hours) and
every socket ticket, as plain JSON in Redis. It is now sealed with the deployment's encryption key
where it must be kept (the launch token and the session), and left out of socket tickets
altogether: the socket reads it from the session it already loads.
"""

import asyncio
import json
import logging
from typing import Any, List

import pytest
from cryptography.fernet import Fernet

from app.core import console_launch, encryption
from app.core.ws_ticket_store import get_ws_ticket_store
from app.services import key_console_socket
from tests._console_link_world import (
    CONTAINER, World, client, mint, open_session,
    world,  # noqa: F401 - the fixture
)
from tests.test_a_console_link_socket_follows_its_key import Socket, _open, _link_socket

EMAIL = "customer@example.test"
EXTERNAL_ID = "whmcs-client-42"


def _raw(store: Any) -> List[str]:
    return [signed for _, signed in store._local.values()]


def _clear_of_the_customer(values: List[str]) -> None:
    assert values, "nothing was stored, so nothing was checked"
    for value in values:
        assert EMAIL not in value and EXTERNAL_ID not in value


def test_the_launch_token_holds_no_customer_in_the_clear(world: World) -> None:
    assert mint(client(world)).status_code == 201
    _clear_of_the_customer(_raw(console_launch.get_launch_store()))


def test_the_session_holds_no_customer_in_the_clear(world: World) -> None:
    open_session(client(world))
    _clear_of_the_customer(_raw(console_launch.get_session_store()))


def test_a_socket_ticket_does_not_carry_the_customer_at_all(world: World) -> None:
    http = client(world)
    session = open_session(http)
    assert http.post("/api/v1/console-launch/tickets", json={"session": session["session"]}).status_code == 201
    values = _raw(get_ws_ticket_store())
    _clear_of_the_customer(values)
    for value in values:
        assert '"subject"' not in value


def test_the_audit_still_names_the_customer(world: World) -> None:
    open_session(client(world))
    [record] = world.actions("integration.instance.console_launch")
    assert record["details"]["subject"] == {"external_id": EXTERNAL_ID, "email": EMAIL}


def test_the_socket_names_the_customer_from_its_session(world: World) -> None:
    http = client(world)
    session = open_session(http)
    ticket = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]}).json()["ticket"]
    principal = _open("terminal", _link_socket(ticket))
    admission = asyncio.run(key_console_socket.admit(Socket({}, CONTAINER), principal, label="terminal"))
    assert admission is not None
    assert (admission.key_actor.subject_external_id, admission.key_actor.subject_email) == (EXTERNAL_ID, EMAIL)


def test_a_session_whose_customer_cannot_be_read_still_opens(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    http = client(world)
    session = open_session(http)
    ticket = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]}).json()["ticket"]
    principal = _open("terminal", _link_socket(ticket))
    # Another worker that resolved a different key (Vault unreadable when it started).
    monkeypatch.setattr(encryption, "_encryption_instance", encryption.DataEncryption(Fernet.generate_key().decode()))
    with caplog.at_level(logging.WARNING):
        admission = asyncio.run(key_console_socket.admit(Socket({}, CONTAINER), principal, label="terminal"))
    assert admission is not None and admission.key_actor.api_key_id == "oak_console"
    assert (admission.key_actor.subject_external_id, admission.key_actor.subject_email) == (None, None)
    assert EMAIL not in caplog.text


def test_a_session_written_before_sealing_is_still_read(world: World) -> None:
    open_session(client(world))
    store = console_launch.get_session_store()
    [(key, (expires, signed))] = list(store._local.items())
    body = json.loads(signed.split(".", 1)[1])
    body.pop("subject_sealed")
    body["subject"] = {"external_id": EXTERNAL_ID, "email": EMAIL}
    grant = console_launch.KeyConsoleGrant.from_json(json.dumps(body))
    assert (grant.subject.external_id, grant.subject.email) == (EXTERNAL_ID, EMAIL)


def test_without_an_encryption_key_no_link_is_minted(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_key() -> Any:
        raise encryption.EncryptionError("No encryption key configured")

    monkeypatch.setattr(console_launch, "get_encryption", no_key)
    response = mint(client(world))
    assert response.status_code == 503
    assert _raw(console_launch.get_launch_store()) == []


def _key_session() -> Any:
    from app.services.session_models import KeyActor, SessionInfo, SessionProtocol

    return SessionInfo(
        session_id="op-1", instance_name=CONTAINER, host="c1", project="p1", protocol=SessionProtocol.TERMINAL,
        user_id="api-key:k1", key_actor=KeyActor(api_key_id="k1", app_name="WHMCS", subject_external_id=EXTERNAL_ID, subject_email=EMAIL),
    )


def test_the_live_session_list_holds_no_customer_in_the_clear(world: World) -> None:
    # The registry hash every worker publishes its sessions to (orcastra:sessions:active).
    snapshot = json.dumps(_key_session().to_snapshot("w1"))
    _clear_of_the_customer([snapshot])
    assert "k1" in snapshot and "WHMCS" in snapshot


def test_another_worker_still_names_the_customer(world: World) -> None:
    from app.services.session_models import SessionInfo

    rebuilt = SessionInfo.from_snapshot(json.loads(json.dumps(_key_session().to_snapshot("w1"))))
    assert rebuilt.key_actor is not None
    assert (rebuilt.key_actor.subject_email, rebuilt.key_actor.subject_external_id) == (EMAIL, EXTERNAL_ID)


def test_a_snapshot_another_key_sealed_keeps_the_session_without_its_customer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.session_models import SessionInfo

    snapshot = json.loads(json.dumps(_key_session().to_snapshot("w1")))
    monkeypatch.setattr(encryption, "_encryption_instance", encryption.DataEncryption(Fernet.generate_key().decode()))
    rebuilt = SessionInfo.from_snapshot(snapshot)
    assert rebuilt.key_actor is not None and rebuilt.key_actor.api_key_id == "k1"
    assert rebuilt.key_actor.subject_email is None
