"""Deleting an organization ends the keys and certificates its people had only because of it.

They kept working: the key acts for its maker and the certificate opens the cluster itself, so a
deleted organization went on reaching its clusters. The deletion now records everybody in it, in the
same transaction, and the loop that serves a removed member ends what they could not make again.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.rbac import Role
from app.models.access_ending_models import EVERYTHING, WAITING, AccessEnding
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.services import ended_access
from app.services.organization_service import OrganizationService
from tests._cluster_access_world import ADMIN, ASKER, LOCAL, RUNNER, SECOND, SYNCED, SYNCED_RUNNER, world
from tests.test_a_removed_person_loses_the_keys_they_made import (  # noqa: F401
    _joined, _swept, audits, clock, role, store,
)


async def _world():
    db = await world()
    db.sync.commit()
    with db.sync.get_bind().connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    return db


async def _deleted(db, organization: int = LOCAL) -> None:
    assert await OrganizationService(db).delete_organization(organization, deleted_by=ADMIN)


async def test_what_only_that_organization_gave_ends_for_everybody_in_it(store, role, audits) -> None:  # noqa: F811
    db = await _world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    store.key("oak_colleague", "lab", by=RUNNER)
    store.certificate("cert_theirs", "lab")
    await _deleted(db)
    await _swept(db)

    assert store.revoked("oak_theirs") and store.revoked("oak_colleague")
    assert store.on_the_cluster == []
    ended = [row for row in audits if row["action"] == "integration.api_key.revoke"]
    assert {row["details"]["removed_by"] for row in ended} == {ADMIN}


async def test_what_another_organization_still_gives_stays(store, role, audits) -> None:  # noqa: F811
    db = await _world()
    await _joined(db)
    await _joined(db, SECOND)
    store.key("oak_two_teams", "lab", "shared")
    store.certificate("cert_shared", "shared")
    await _deleted(db)
    await _swept(db)

    assert store.opens("oak_two_teams") == ["shared"]
    assert store.on_the_cluster == ["cert_shared"]


async def test_an_administrators_own_keys_stay(store, role, audits) -> None:  # noqa: F811
    db = await _world()
    await _joined(db)
    role["now"] = Role.ADMIN
    store.key("oak_admin", "lab")
    await _deleted(db)
    await _swept(db)

    assert store.opens("oak_admin") == ["lab"]


async def test_whoever_created_it_without_a_member_row_loses_theirs_too(store, role, audits) -> None:  # noqa: F811
    db = await _world()
    (await db.get(Organization, LOCAL)).created_by = ASKER
    await db.commit()
    store.key("oak_creator", "lab")
    await _deleted(db)
    await _swept(db)

    assert store.revoked("oak_creator")


async def test_whoever_registered_its_cluster_loses_theirs_though_no_longer_a_member(store, role, audits) -> None:  # noqa: F811
    """The registration alone kept their key working, and it goes with the organization."""
    db = await _world()
    binding = (await db.execute(select(OrganizationCluster).where(
        OrganizationCluster.organization_id == LOCAL, OrganizationCluster.cluster_id == "lab",
    ))).scalar_one()
    binding.registered_by = ASKER
    await db.commit()
    store.key("oak_registrant", "lab")
    await _deleted(db)
    await _swept(db)

    assert store.revoked("oak_registrant")


async def test_the_address_that_synced_an_organization_is_not_one_of_its_people(store, role, audits) -> None:  # noqa: F811
    db = await _world()
    (await db.get(Organization, SYNCED)).created_by = ASKER
    await db.commit()
    await _deleted(db, SYNCED)

    people = set((await db.execute(select(AccessEnding.user_email))).scalars())
    assert people == {SYNCED_RUNNER}


async def test_a_cluster_handed_to_another_organization_first_stays_with_whoever_is_in_it(store, role, audits) -> None:  # noqa: F811
    """Moving a cluster: bound to the new organization, then the old one is deleted."""
    db = await _world()
    await _joined(db)
    await _joined(db, SECOND)
    db.add(OrganizationCluster(organization_id=SECOND, cluster_id="lab", registered_by=ASKER))
    await db.commit()
    store.key("oak_moved", "lab")
    store.key("oak_stayed_behind", "lab", by=RUNNER)
    await _deleted(db)
    await _swept(db)

    assert store.opens("oak_moved") == ["lab"]
    assert store.revoked("oak_stayed_behind")


async def test_a_buyers_older_key_is_not_the_deleted_buyers_to_end(store, role, audits, clock) -> None:  # noqa: F811
    db = await _world()
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id="sold", registered_by=None))
    (await db.get(Organization, LOCAL)).source = "orcahub"
    await db.commit()
    joined = datetime.now(timezone.utc) - timedelta(days=5)
    await _joined(db, at=joined)
    store.key("oak_before", "sold", created_at=(joined - timedelta(days=1)).isoformat())
    store.key("oak_after", "sold", created_at=(joined + timedelta(days=1)).isoformat())
    await _deleted(db)
    await _swept(db)

    assert store.opens("oak_before") == ["sold"] and store.revoked("oak_after")


async def test_the_work_is_stored_with_the_deletion_and_outlives_it(store, role, audits) -> None:  # noqa: F811
    db = await _world()
    await _joined(db)
    store.away.add("lab")
    store.certificate("cert_theirs", "lab")
    await _deleted(db)

    rows = (await db.execute(
        select(AccessEnding).where(AccessEnding.user_email == ASKER.lower()).execution_options(populate_existing=True)
    )).scalars().all()
    assert {row.cluster_id for row in rows} == {"lab", "shared", EVERYTHING}
    assert {(row.organization_id, row.state) for row in rows} == {(None, WAITING)}
    assert all(row.member_since is not None for row in rows), "read as a taken role it would end everything they have"
    assert not (await db.execute(select(OrganizationMember).where(OrganizationMember.organization_id == LOCAL))).first()
    await _swept(db)
    assert store.on_the_cluster == ["cert_theirs"], "the cluster is away, so it is asked again later"


async def test_a_deletion_the_database_refuses_ends_nothing(store, role, audits, monkeypatch) -> None:  # noqa: F811
    db = await _world()
    await _joined(db)
    commit = db.commit

    async def refused():
        raise RuntimeError("still referenced")

    monkeypatch.setattr(db, "commit", refused)
    with pytest.raises(RuntimeError):
        await _deleted(db)
    await db.rollback()
    monkeypatch.setattr(db, "commit", commit)

    assert not (await db.execute(select(AccessEnding))).first()
    assert await db.get(Organization, LOCAL) is not None


async def test_the_loop_is_woken_at_once(store, role, audits, monkeypatch) -> None:  # noqa: F811
    woken = []
    monkeypatch.setattr(ended_access, "kick", lambda *_a: woken.append(True))
    await _deleted(await _world())

    assert woken
