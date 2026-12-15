# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""Settings > Integrations > App Credentials: only an Administrator reads or changes the allow-list.

The routes are the real ones under /credential-sources with the real role gate. A write is checked
before it is stored, honours read-only mode and is audited. Test reads a source on one instance and
answers with key names only: the value never leaves the server, not even to an Administrator.
"""

import logging

import pytest

from app.services.instance_credentials import reader
from tests._instance_credentials_world import (
    ADMIN, CLUSTER, INSTANCE, PARTNER, PROJECT, CANARY, TENANT, World, add_source, client,
    world,  # noqa: F401 - the fixture
)

BASE = "/api/v1/credential-sources"
NEW = {
    "id": "nextcloud", "label": "Nextcloud admin", "path": "/var/lib/nextcloud/first-login.json",
    "format": "json", "keys": ["admin.user", "admin.password"],
}


@pytest.mark.parametrize("user", [PARTNER, TENANT], ids=["partner", "tenant"])
async def test_no_one_but_an_administrator_reaches_the_allow_list(world: World, user) -> None:
    await add_source(world)
    world.user = user
    http = client(world)
    answers = [
        http.get(BASE).status_code,
        http.post(BASE, json=NEW).status_code,
        http.put(f"{BASE}/wordpress", json={k: v for k, v in NEW.items() if k != "id"}).status_code,
        http.delete(f"{BASE}/wordpress").status_code,
        http.post(f"{BASE}/wordpress/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE}).status_code,
    ]
    assert answers == [403] * 5
    assert world.guest_paths == []
    assert len((await world.db.execute(__import__("sqlalchemy").text("SELECT id FROM credential_sources"))).all()) == 1


async def test_an_administrator_adds_edits_and_removes_a_source(world: World) -> None:
    http = client(world)
    created = http.post(BASE, json=NEW)
    assert created.status_code == 201, created.text
    assert created.json()["created_by"] == ADMIN.email and created.json()["enabled"] is True

    listed = http.get(BASE)
    assert listed.headers["cache-control"] == "no-store, private"
    assert [s["id"] for s in listed.json()["sources"]] == ["nextcloud"] and listed.json()["limit"] == 50

    edit = {**{k: v for k, v in NEW.items() if k != "id"}, "keys": ["admin.password"], "enabled": False}
    updated = http.put(f"{BASE}/nextcloud", json=edit)
    assert updated.status_code == 200 and updated.json()["keys"] == ["admin.password"] and not updated.json()["enabled"]

    assert http.delete(f"{BASE}/nextcloud").status_code == 204
    assert http.delete(f"{BASE}/nextcloud").status_code == 404
    assert [r["action"] for r in world.settings_audit] == [
        "deployment.credential_source.create", "deployment.credential_source.update", "deployment.credential_source.delete",
    ]


@pytest.mark.parametrize("change, says", [
    ({"path": "/proc/self/environ"}, "/proc"),
    ({"path": "/srv/../etc/shadow"}, "plain form"),
    ({"keys": []}, "at least one"),
    ({"keys": ["a b"]}, "not a valid json key"),
    ({"id": "Bad Id"}, "lowercase"),
    ({"format": "yaml"}, ""),
    ({"surprise": 1}, ""),
])
async def test_a_broken_source_is_refused_before_it_is_stored(world: World, change, says: str) -> None:
    response = client(world).post(BASE, json={**NEW, **change})
    assert response.status_code == 422, response.text
    assert says in response.text
    assert world.settings_audit == []


async def test_an_id_is_taken_once(world: World) -> None:
    http = client(world)
    assert http.post(BASE, json=NEW).status_code == 201
    taken = http.post(BASE, json=NEW)
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "source_exists"


async def test_writes_honour_read_only_mode_and_test_does_not_write(world: World) -> None:
    await add_source(world)
    world.read_only = True
    http = client(world)
    assert http.post(BASE, json=NEW).status_code == 403
    assert http.delete(f"{BASE}/wordpress").status_code == 403
    test = http.post(f"{BASE}/wordpress/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE})
    assert test.status_code == 200


async def test_the_test_button_names_the_keys_and_never_their_values(world: World, caplog: pytest.LogCaptureFixture) -> None:
    await add_source(world, enabled=False)  # an Administrator checks a source before turning it on
    with caplog.at_level(logging.DEBUG):
        response = client(world).post(
            f"{BASE}/wordpress/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE},
        )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ready": True, "state": "ready", "reason": None, "message": "Every key was found.",
        "found_keys": ["ADMIN_USER", "ADMIN_PASSWORD"], "missing_keys": [],
    }
    assert CANARY not in response.text and CANARY not in caplog.text and CANARY not in str(world.settings_audit)
    [record] = [r for r in world.settings_audit if r["action"] == "deployment.credential_source.test"]
    assert record["details"]["keys"] == ["ADMIN_PASSWORD", "ADMIN_USER"] and record["target_host"] == CLUSTER


@pytest.mark.parametrize("guest, state, reason, found, missing", [
    (reader.GuestFile(reader.ABSENT), "not_ready", "file_missing", [], ["ADMIN_USER", "ADMIN_PASSWORD"]),
    (b"ADMIN_USER=admin\n", "not_ready", "keys_missing", ["ADMIN_USER"], ["ADMIN_PASSWORD"]),
    (reader.FileUnreadable("symlink"), "unreadable", "symlink", [], ["ADMIN_USER", "ADMIN_PASSWORD"]),
])
async def test_the_test_button_says_why_a_source_is_not_ready(world: World, guest, state, reason, found, missing) -> None:
    await add_source(world)
    world.guest = guest
    response = client(world).post(f"{BASE}/wordpress/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE})
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["ready"], data["state"], data["reason"], data["found_keys"], data["missing_keys"]) == (
        False, state, reason, found, missing,
    )
    assert data["message"]


async def test_the_test_button_reports_a_missing_instance_and_a_spent_budget(world: World) -> None:
    await add_source(world)
    http = client(world)
    missing = http.post(f"{BASE}/wordpress/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": "gone-1"})
    assert missing.status_code == 404
    answers = [
        http.post(f"{BASE}/wordpress/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE}).status_code
        for _ in range(20)
    ]
    assert answers[-1] == 429 and answers.count(200) == 19
    assert http.post(f"{BASE}/nope/test", json={"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE}).status_code == 404
