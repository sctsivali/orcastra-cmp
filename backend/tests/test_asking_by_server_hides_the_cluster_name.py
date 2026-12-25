"""Someone refused because their server is already registered can ask for it without learning its name.

They typed an id of their own, so every place they read calls the request by that id until they reach
the cluster. The people who answer see the real cluster.
"""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.models.cluster_access_models import ClusterAccessRequest
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import OrganizationCluster
from app.routers import cluster_access
from app.services.cluster_access import listing, requests, sweeper
from tests._cluster_access_world import ASKER, LOCAL, RUNNER, admin, user, world
from tests._registered_servers import MemoryVault, Servers, manager

LAB = "https://203.0.113.10:8443"
MEMBER_TWO = "https://203.0.113.11:8443"
CERT, OTHER_CERT = "a" * 64, "b" * 64


@pytest.fixture
def audits(monkeypatch):
    seen = []
    monkeypatch.setattr(requests.activity_logger, "log_activity", lambda **kw: seen.append(kw))
    monkeypatch.setattr(sweeper, "kick", lambda: None)
    return seen


@pytest.fixture
def vault(monkeypatch, audits):
    store = MemoryVault()
    store.add("lab", LAB, pin=CERT)
    servers = Servers(monkeypatch)
    servers.answer(LAB, CERT)
    servers.answer(MEMBER_TWO, CERT)
    monkeypatch.setattr(cluster_access, "get_cert_manager", lambda: manager(store))
    monkeypatch.setattr(cluster_access, "spend_registration_budget", lambda kind, *_a, **_k: store.spent.append(kind))
    store.spent = []
    return store


async def _ask(db, typed="andi-new", endpoint=LAB, who=None):
    body = cluster_access.AskForAccess(cluster_id=typed, endpoint=endpoint)
    return await cluster_access.ask_for_access(body, who or user(ASKER), db)


async def _refused(call, status, code):
    with pytest.raises(HTTPException) as caught:
        await call
    assert (caught.value.status_code, caught.value.detail["error"]) == (status, code), caught.value.detail
    return caught.value.detail


@pytest.mark.parametrize("endpoint", [LAB, MEMBER_TWO], ids=["same-address", "another-member"])
async def test_the_request_goes_to_the_people_who_run_the_server(vault, audits, endpoint) -> None:
    db = await world()
    answer = await _ask(db, endpoint=endpoint)
    row = (await db.execute(select(ClusterAccessRequest))).scalar_one()
    assert (row.cluster_id, row.registration_id, row.asked_as) == ("lab", "reg-lab", "andi-new")
    asked = (await listing.to_answer(db, user(RUNNER))).requests
    assert [(r.id, r.cluster_id) for r in asked] == [(answer.id, "lab")]
    assert (audits[0]["target_id"], audits[0]["details"]["asked_as"]) == ("lab", "andi-new")


async def test_the_requester_reads_only_the_id_they_typed(vault) -> None:
    db = await world()
    answer = await _ask(db)
    listed = await listing.mine(db, user(ASKER))
    for shown in (answer, listed.requests[0]):
        assert (shown.cluster_id, shown.asked_as) == ("andi-new", "andi-new")
        assert '"lab"' not in shown.model_dump_json() and "reg-lab" not in shown.model_dump_json()


async def test_a_declined_request_still_hides_it(vault) -> None:
    db = await world()
    answer = await _ask(db)
    await requests.decline(db, user(RUNNER), answer.id)
    assert (await listing.mine(db, user(ASKER))).requests[0].cluster_id == "andi-new"
    detail = await _refused(_ask(db, typed="andi-third"), 409, "declined_recently")
    assert "lab" not in str(detail)


async def test_the_name_shows_once_they_reach_the_cluster_and_hides_again_after(vault) -> None:
    db = await world()
    answer = await _ask(db)
    await requests.approve(db, user(RUNNER), answer.id, "view")
    given = await listing.mine(db, user(ASKER))
    assert given.view_only_clusters == ["lab"]
    assert (given.requests[0].state, given.requests[0].cluster_id, given.requests[0].asked_as) == (
        "approved", "lab", "andi-new")
    viewer = (await listing.to_answer(db, user(RUNNER))).viewers[0]
    await requests.remove_viewer(db, user(RUNNER), viewer.id)
    taken = await listing.mine(db, user(ASKER))
    assert [(r.state, r.cluster_id) for r in taken.requests] == [("expired", "andi-new")]


async def test_a_second_id_for_the_server_is_the_same_request(vault) -> None:
    """Shown under the id they typed last, which is the one on the page that offers it."""
    db = await world()
    first = await _ask(db)
    again = await _ask(db, typed="andi-third", endpoint=MEMBER_TWO)
    assert (again.id, again.cluster_id) == (first.id, "andi-third")
    assert [r.cluster_id for r in (await listing.mine(db, user(ASKER))).requests] == ["andi-third"]


async def test_asking_by_the_real_id_still_works_without_a_server(vault, monkeypatch) -> None:
    """Vault is needed only to recognize a server."""
    monkeypatch.setattr(cluster_access, "get_cert_manager", lambda: pytest.fail("Vault was read"))
    db = await world()
    answer = await _ask(db, typed="lab", endpoint=None)
    assert (answer.cluster_id, answer.asked_as) == ("lab", None)


async def test_a_server_nobody_registered_is_no_request(vault) -> None:
    await _refused(_ask(await world(), endpoint="https://203.0.113.77:8443"), 404, "cluster_not_registered")


async def test_a_server_registered_without_an_owner_points_to_an_administrator(vault) -> None:
    vault.add("orphan", "https://203.0.113.50:8443", pin="d" * 64)
    detail = await _refused(_ask(await world(), endpoint="https://203.0.113.50:8443"), 409, "cluster_has_no_runner")
    assert "orphan" not in str(detail) and "Administrator" in detail["message"]


async def test_nobody_is_introduced_to_someone_who_only_claimed_the_address(vault) -> None:
    db = await world()
    vault.add("alone", "https://203.0.113.60:8443", trusted=False)
    detail = await _refused(_ask(db, endpoint="https://203.0.113.60:8443"), 409, "server_already_registered")
    assert detail["unconfirmed"] is True and "alone" not in str(detail)
    assert (await db.execute(select(ClusterAccessRequest))).first() is None


async def test_looking_at_a_server_counts_as_a_registration(vault) -> None:
    db = await world()
    await _ask(db)
    await _ask(db, typed="shared", endpoint=None)
    assert vault.spent == ["register", "access-request"]


async def test_of_two_registrations_the_one_someone_runs_is_asked(vault) -> None:
    db = await world()
    vault.add("a-orphan", MEMBER_TWO, pin=CERT)
    answer = await _ask(db, endpoint=MEMBER_TWO)
    row = await db.get(ClusterAccessRequest, answer.id)
    assert row.cluster_id == "lab"


async def test_the_registration_at_that_very_address_comes_first(vault) -> None:
    db = await world()
    vault.add("z-clone", MEMBER_TWO, pin=CERT)
    db.add_all([
        OrganizationCluster(organization_id=LOCAL, cluster_id="z-clone", registered_by=RUNNER),
        ClusterRegistration(cluster_id="z-clone", registration_id="reg-z"),
    ])
    await db.commit()
    answer = await _ask(db, endpoint=MEMBER_TWO)
    assert (await db.get(ClusterAccessRequest, answer.id)).cluster_id == "z-clone"


async def test_an_administrator_has_nothing_to_ask_for(vault) -> None:
    await _refused(_ask(await world(), who=admin()), 409, "already_has_access")


@pytest.mark.parametrize("endpoint", [
    "https://metadata.google.internal:80", "ftp://203.0.113.10", "https://203.0.113.10", "https://lab.example.test:99999",
])
def test_the_address_is_checked_like_a_registration(endpoint) -> None:
    with pytest.raises(ValidationError):
        cluster_access.AskForAccess(cluster_id="andi-new", endpoint=endpoint)
