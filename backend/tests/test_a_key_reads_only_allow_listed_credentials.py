# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""An integration key reads an app's credentials only from sources an Administrator allow-listed.

Driven through the real route with the real gate: the capability is explicit-only, the grant must
reach `write` on the cluster for the project, the caller names a source and never a path, a guest
that has not written the file yet answers 409 `ready: false`, budgets per key and per instance
fail closed, and no value reaches the audit trail, a log line or an error body.
"""

import logging

import pytest

from app.core.sale_term import READ_ONLY
from app.services.instance_credentials import reader
from app.services.key_paid_term import PURCHASE_CLUSTERS
from tests._instance_credentials_world import (
    CLUSTER, ENV_FILE, HEADERS, INSTANCE, PROJECT, CANARY, World, add_source, ask, client, make_key,
    world,  # noqa: F401 - the fixture
)

READ = "integration.instance.credentials_read"


async def test_a_key_reads_the_allow_listed_keys_and_nothing_else(world: World, caplog: pytest.LogCaptureFixture) -> None:
    await add_source(world)
    with caplog.at_level(logging.DEBUG):
        response = ask(client(world))

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store" and response.headers["pragma"] == "no-cache"
    assert response.json() == {
        "ready": True, "source_id": "wordpress", "cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE,
        "fields": {"ADMIN_USER": "admin", "ADMIN_PASSWORD": CANARY},
    }
    assert "not-allow-listed" not in response.text, "a key the source does not list never leaves"
    assert world.guest_paths == ["/root/.app-credentials.env"]

    [record] = world.actions(READ)
    assert record["result"] == "success" and record["key_id"] == "oak_creds"
    assert record["details"] == {"source_id": "wordpress", "keys": ["ADMIN_PASSWORD", "ADMIN_USER"]}
    assert (record["target_organization_id"], record["target_organization_slug"]) == (7, "org-seven")
    assert CANARY not in str(world.audit) and CANARY not in caplog.text


async def test_a_path_cannot_be_sent(world: World) -> None:
    await add_source(world)
    http = client(world)
    for extra in ({"path": "/etc/shadow"}, {"source_id": "../../etc/shadow"}, {"source_id": "/etc/shadow"}, {"keys": ["X"]}):
        response = ask(http, **extra)
        assert response.status_code == 422, (extra, response.text)
    assert world.guest_paths == [], "nothing was read for a refused request"


@pytest.mark.parametrize(
    "key, status, says",
    [
        (make_key(capabilities=None), 403, "instance.credentials"),
        (make_key(capabilities=("inventory.read", "lxd.proxy", "instance.files", "instance.exec")), 403, "instance.credentials"),
        (make_key(projects=("tenant-b",)), 403, "project"),
        (make_key(permissions=("read",)), 403, "requires write"),
        (make_key(cluster_permissions=[], _held_cluster_permissions=[{"cluster_id": CLUSTER}]), 404, "cluster_not_registered"),
        (make_key(cluster_permissions=[{"cluster_id": "lab-2", "permissions": ["read", "write"], "projects": ["*"]}]), 403, "cluster"),
        (make_key(**{PURCHASE_CLUSTERS: {CLUSTER: READ_ONLY}}), 403, "purchase_read_only"),
        (make_key(is_revoked=True), 401, "revoked"),
        (make_key(is_active=False), 401, ""),
        (make_key(expires_at="2020-01-01T00:00:00+00:00"), 401, ""),
    ],
    ids=["legacy", "no-capability", "other-project", "read-grant", "paused-grant", "other-cluster", "retention",
         "revoked", "inactive", "expired"],
)
async def test_a_key_that_may_not_read_is_refused_before_the_guest(world: World, key, status, says) -> None:
    await add_source(world)
    world.key = key
    response = ask(client(world))
    assert response.status_code == status, response.text
    assert says in response.text
    assert world.guest_paths == []
    assert all(r["result"] == "failure" for r in world.actions(READ))


async def test_a_refused_capability_is_audited_with_where_it_pointed(world: World) -> None:
    await add_source(world)
    world.key = make_key(capabilities=("inventory.read",))
    assert ask(client(world)).status_code == 403
    [record] = world.actions(READ)
    assert record["result"] == "failure" and record["target_id"] == INSTANCE
    assert record["details"] == {"source_id": "wordpress"}


async def test_a_wildcard_project_grant_reaches_the_project(world: World) -> None:
    await add_source(world)
    world.key = make_key(projects=("*",))
    assert ask(client(world)).status_code == 200


async def test_a_view_only_default_refuses(world: World) -> None:
    await add_source(world)
    world.view_only_default = True
    response = ask(client(world))
    assert response.status_code == 403 and world.guest_paths == []


async def test_an_unknown_or_turned_off_source_is_404(world: World) -> None:
    http = client(world)
    response = ask(http)
    assert response.status_code == 404 and response.json()["detail"]["code"] == "source_not_found"
    await add_source(world, enabled=False)
    assert ask(http).status_code == 404
    assert world.guest_paths == []
    assert [r["result"] for r in world.actions(READ)] == ["failure", "failure"]


@pytest.mark.parametrize(
    "guest, reason",
    [
        (reader.GuestFile(reader.ABSENT), "file_missing"),
        (reader.GuestFile(reader.NOT_RUNNING, instance_status="Stopped"), "instance_not_running"),
        (reader.GuestFile(reader.AGENT_UNAVAILABLE), "guest_agent_unavailable"),
        (b"ADMIN_USER='adm", "file_incomplete"),
    ],
)
async def test_a_guest_not_ready_yet_answers_409_ready_false(world: World, guest, reason: str) -> None:
    await add_source(world)
    world.guest = guest
    response = ask(client(world))
    assert response.status_code == 409, response.text
    assert response.headers["retry-after"] == "10" and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["ready"] is False and data["reason"] == reason and data["retry_after"] == 10
    assert "fields" not in data
    assert world.actions(READ) == [], "a poll that discloses nothing is not an audit event"


async def test_keys_not_written_yet_are_named_but_no_value_is_returned(world: World) -> None:
    await add_source(world)
    world.guest = b"ADMIN_USER=admin\n"
    response = ask(client(world))
    assert response.status_code == 409
    data = response.json()
    assert (data["reason"], data["missing_keys"]) == ("keys_missing", ["ADMIN_PASSWORD"])
    assert "admin" not in str(data.get("fields")), "a partial read hands out nothing"


@pytest.mark.parametrize(
    "guest, reason",
    [
        (reader.FileUnreadable("symlink"), "symlink"),
        (reader.FileUnreadable("not_a_file"), "not_a_file"),
        (reader.FileUnreadable("too_large"), "too_large"),
        (b"ADMIN_USER=admin\nADMIN_PASSWORD=\x1b[2Jfake\n", "value_not_printable"),
        (b"\xff\xfe", "not_utf8"),
    ],
)
async def test_a_file_that_can_never_be_read_as_configured_is_422(world: World, guest, reason: str) -> None:
    await add_source(world)
    world.guest = guest
    response = ask(client(world))
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert (detail["code"], detail["reason"]) == ("source_unreadable", reason)
    [record] = world.actions(READ)
    assert record["result"] == "failure" and record["details"]["reason"] == reason
    assert "fake" not in response.text and "fake" not in str(world.audit)


async def test_another_projects_instance_is_refused_even_with_its_name(world: World) -> None:
    await add_source(world)
    response = ask(client(world), project="tenant-b")
    assert response.status_code == 403 and world.guest_paths == []


async def test_the_budget_per_instance_stops_a_tight_poll(world: World) -> None:
    await add_source(world)
    http = client(world)
    answers = [ask(http).status_code for _ in range(13)]
    assert answers[:12] == [200] * 12 and answers[12] == 429
    refused = ask(http)
    assert refused.headers["retry-after"] == "60" and refused.json()["detail"]["code"] == "rate_limited"
    assert len(world.guest_paths) == 12, "a refused read never reaches the guest"
    denied = [r for r in world.audit if r["result"] == "denied"]
    assert len(denied) == 2 and all(r["error_message"] == "rate_limited" for r in denied)


async def test_the_budget_per_key_spans_instances(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "integration_credentials_reads_per_key_per_minute", 2)
    await add_source(world)
    http = client(world)
    assert [ask(http).status_code for _ in range(3)] == [200, 200, 429]


async def test_the_budget_fails_closed_when_it_cannot_count(world: World) -> None:
    await add_source(world)
    world.budget_store_down = True
    response = ask(client(world))
    assert response.status_code == 503 and response.json()["detail"]["code"] == "budget_unavailable"
    assert world.guest_paths == []
    assert [(r["result"], r["error_message"]) for r in world.audit] == [("denied", "budget_unavailable")]


async def test_read_only_mode_does_not_stop_a_read(world: World) -> None:
    await add_source(world)
    world.read_only = True
    assert ask(client(world)).status_code == 200


async def test_a_key_lists_the_sources_it_may_read_without_their_paths(world: World) -> None:
    await add_source(world)
    await add_source(world, "ghost", label="Ghost", path="/srv/ghost.json", format="json", keys=["admin.password"])
    await add_source(world, "off", enabled=False)
    response = client(world).get("/api/v1/integrations/instance-credentials/sources", headers=HEADERS)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {"sources": [
        {"id": "ghost", "label": "Ghost", "format": "json", "keys": ["admin.password"]},
        {"id": "wordpress", "label": "WordPress admin", "format": "env", "keys": ["ADMIN_USER", "ADMIN_PASSWORD"]},
    ]}
    assert "/srv" not in response.text and "/root" not in response.text

    world.key = make_key(capabilities=("inventory.read",))
    assert client(world).get("/api/v1/integrations/instance-credentials/sources", headers=HEADERS).status_code == 403


def test_the_fixture_file_carries_the_secret_the_sweeps_look_for() -> None:
    assert CANARY.encode() in ENV_FILE and HEADERS["X-API-Key-ID"] == "oak_creds"
