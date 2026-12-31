"""End the API keys and cluster certificates somebody made for a cluster they no longer reach.

A key acts for whoever made it and a certificate opens the cluster itself, so both kept working after
the person was removed. Whoever is removed from an organization, stops being a partner of it, or is in one
that is deleted, has the clusters it holds recorded (`record`), and an Administrator who takes a role records the whole person
(`record_everything`), in the transaction that does it. A loop on every worker then ends what they could not make again today
(services/maker_rights.py). A cluster or key store that does not answer is asked again until it does.

What stays:
- everything of an Administrator;
- a key's access to the other clusters that person still has;
- the key that connects an organization to OrcaHub. Ending it would stop sales and the member sync of
  the whole organization, so it is reported in User Groups until its secret is replaced;
- an add-on, which belongs to the organization. One the person publishes themselves is suspended;
- what they had before they joined an organization that only bought the cluster, and an older certificate
  while they run another organization that holds it. Otherwise whoever adds and removes an address could
  end keys that were never theirs to give.

important: nothing else starts this. Taking a cluster out of an organization ends no key: that is also
how a cluster moves to another one. Before an organization is deleted, a cluster that has to outlive it
is bound to another first, or its people lose the keys they made for it. Keys of people who left before this existed are not touched, since an integration may depend
on one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import socket
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from secrets import token_hex
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, case, delete, exists, func, not_, or_, select, update

from app.core.rbac import ROLE_HIERARCHY, Role
from app.editions import current_edition
from app.models.access_ending_models import DONE, EVERYTHING, KEPT, WAITING, AccessEnding
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.services import maker_rights
from app.services.activity_logger import get_activity_logger
from app.services.cluster_access import role_ended
from app.services.cluster_access.common import aware, now
from app.services.cluster_parties import RUNNING_ROLES
from app.services.key_party_bound import forget_cluster_bounds
from app.services.shared_cluster_audit import _dialect_name

logger = logging.getLogger(__name__)
activity_logger = get_activity_logger()

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
TICK_SECONDS = 15.0
HOUSEKEEPING_EVERY_TICKS = 240
BATCH = 8
# Longer than a batch whose clusters all time out.
LEASE = timedelta(minutes=10)
BACKOFF = (15, 60, 300, 900, 1800)
# A session carries the role it was opened with, so it can still make a key until its token ends: minutes
# as a rule, an hour with Authentik's own default. Each look ends what was made since the last one.
LOOK_AGAIN_AFTER = (timedelta(minutes=3), timedelta(minutes=15), timedelta(minutes=65))
# A connection key only has to be looked at again to notice that its secret was replaced.
KEPT_CHECK = timedelta(minutes=10)
# An Administrator's removal takes the role away after it commits. Before that the person still reads as
# whatever they were, so other workers leave the row to the request for this long.
ROLE_CHANGE_FOLLOWS = timedelta(seconds=30)
KEEP_DONE = timedelta(days=7)

CLUSTER_UNREACHABLE = "cluster_unreachable"
CLUSTER_UNREGISTERED = "cluster_unregistered"
KEY_STORE_UNAVAILABLE = "key_store_unavailable"
ROLE_UNKNOWN = "role_unknown"
CONNECTION_KEY = "connection_key"


@dataclass(frozen=True)
class _Lost:
    id: int
    lock: str
    cluster_id: str
    email: str
    organization_id: Optional[int]
    requested_by: str
    requested_at: datetime
    member_since: Optional[datetime]
    only_bought: bool

    @property
    def role_taken(self) -> bool:
        """Rather than a removal whose organization has been deleted since."""
        return self.organization_id is None and self.member_since is None


@dataclass
class _Outcome:
    state: str
    reason: Optional[str] = None
    # Names of connection keys: the ones whose home is the organization the row is about, and any other.
    here: List[str] = field(default_factory=list)
    elsewhere: List[str] = field(default_factory=list)


def _same(value: Any, email: str) -> bool:
    return str(value or "").strip().lower() == email


# An organization, the address of somebody who loses their place in it, and when they got that place.
Left = Tuple[int, str, datetime]
# A cluster, a person and an organization, with `member_since` and `only_bought` of the row.
_Rows = Mapping[Tuple[str, str, Optional[int]], Tuple[Optional[datetime], bool]]


async def record(db: Any, left: Iterable[Left], *, by: Optional[str], role_change_follows: bool = False) -> None:
    """Store what these people had in the organizations they left. The caller commits it with the removal.

    important: after member_removals.hold_rosters, like every write to a roster, so two changes to one
    organization wait for each other instead of deadlocking.
    """
    people: Dict[int, Dict[str, datetime]] = {}
    for organization_id, address, joined_at in left:
        there, email = people.setdefault(organization_id, {}), address.strip().lower()
        there[email] = min(aware(joined_at), there.get(email, aware(joined_at)))
    if not people:
        return
    only_bought = and_(
        Organization.source == "orcahub", OrganizationCluster.registered_by.is_(None), OrganizationCluster.granted_by.is_(None)
    )
    held = (await db.execute(
        select(OrganizationCluster.cluster_id, OrganizationCluster.organization_id, only_bought)
        .join(Organization, Organization.id == OrganizationCluster.organization_id)
        .where(OrganizationCluster.organization_id.in_(sorted(people)))
    )).all()
    rows: Dict[Tuple[str, str, Optional[int]], Tuple[Optional[datetime], bool]] = {
        (cluster_id, email, org): (since, bool(bought))
        for cluster_id, org, bought in [*held, *((EVERYTHING, org, False) for org in people)]
        for email, since in people[org].items()
    }
    await _write(db, rows, by=by, at=now(), wait=ROLE_CHANGE_FOLLOWS if role_change_follows else timedelta())


async def record_everything(db: Any, email: str, *, by: Optional[str]) -> None:
    """Store that an Administrator takes this person's role: whatever they made is looked at, wherever
    it is. Asking again after a role change that did not go through starts over."""
    email = email.strip().lower()
    await _hold_person(db, email)
    await db.execute(delete(AccessEnding).where(
        AccessEnding.user_email == email, AccessEnding.organization_id.is_(None)
    ).execution_options(synchronize_session=False))
    # Without the role it no longer matters which organization gave what, so an answer that is on its way
    # for one of these rows is not the last word either.
    # important: never wait for a row here. A removal from another organization takes the same rows in an
    # order of its own. Whatever is skipped gets a row without an organization (_find_everything).
    open_rows = (await db.execute(
        select(AccessEnding.id)
        .where(AccessEnding.user_email == email, AccessEnding.state != DONE)
        .with_for_update(skip_locked=True)
    )).scalars().all()
    at = now()
    await db.execute(update(AccessEnding).where(AccessEnding.id.in_(open_rows)).values(
        # New again, so the look that starts once the role is gone (`kick`) takes them along.
        member_since=None, locked_by=None, lease_until=None, attempts=0, next_attempt_at=at + ROLE_CHANGE_FOLLOWS,
    ).execution_options(synchronize_session=False))
    await _write(db, {(EVERYTHING, email, None): (None, False)}, by=by, at=at, wait=ROLE_CHANGE_FOLLOWS)


async def _hold_person(db: Any, email: str) -> None:
    """One writer at a time for the rows without an organization, which no index keeps unique: a deleted
    organization leaves its rows without one, next to the ones that never had one."""
    if _dialect_name(db) == "postgresql":
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"access-ending:{email}", 0))))


async def _write(db: Any, rows: _Rows, *, by: Optional[str], at: datetime, wait: timedelta) -> None:
    if _dialect_name(db) == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    fresh = {
        "requested_by": by or "unknown", "requested_at": at, "state": WAITING, "reason": None, "kept_keys": None,
        "attempts": 0, "last_attempt_at": None, "settled_at": None, "locked_by": None, "lease_until": None,
        "next_attempt_at": at + wait,
    }
    statement = insert(AccessEnding).values([
        {
            "cluster_id": cluster_id, "user_email": email, "organization_id": organization_id,
            "member_since": since, "only_bought": only_bought, **fresh,
        }
        for (cluster_id, email, organization_id), (since, only_bought) in sorted(
            rows.items(), key=lambda row: (row[0][0], row[0][1], row[0][2] or 0)
        )
    ])
    # An earlier removal that is not finished still has to end what it was about.
    unfinished_before = AccessEnding.state != DONE
    since = case(
        (and_(
            unfinished_before,
            or_(AccessEnding.member_since.is_(None), AccessEnding.member_since < statement.excluded.member_since),
        ), AccessEnding.member_since),
        else_=statement.excluded.member_since,
    )
    only_bought = and_(
        statement.excluded.only_bought, or_(not_(unfinished_before), AccessEnding.only_bought)
    )
    # A row without an organization never conflicts: SQL holds no two NULLs equal.
    await db.execute(statement.on_conflict_do_update(
        index_elements=["cluster_id", "user_email", "organization_id"],
        set_={**fresh, "member_since": since, "only_bought": only_bought},
    ))


def holds_the_secret(metadata: Mapping[str, Any], email: str) -> bool:
    """Whether this person was the last one shown the key's secret."""
    return _same(metadata.get("secret_shown_to") or metadata.get("created_by"), email)


def _grants(metadata: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [grant for grant in (metadata.get("cluster_permissions") or []) if isinstance(grant, dict)]


def _in_use_by(metadata: Mapping[str, Any], email: str) -> bool:
    from app.core.api_key_expiry import classify_key
    from app.services.add_on_credential_edits import is_add_on_credential

    return (
        holds_the_secret(metadata, email)
        and not is_add_on_credential(metadata)
        and classify_key(metadata) == "active"
    )


def _opens(metadata: Mapping[str, Any], email: str, cluster_id: str) -> bool:
    return _in_use_by(metadata, email) and any(grant.get("cluster_id") == cluster_id for grant in _grants(metadata))


def _made(metadata: Mapping[str, Any]) -> Optional[datetime]:
    """Since when they have this key or certificate, None when its record does not say."""
    value = metadata.get("secret_shown_at") if metadata.get("secret_shown_to") else metadata.get("created_at")
    try:
        return aware(datetime.fromisoformat(str(value).replace("Z", "+00:00"))) if value else None
    except ValueError:
        return None


async def _role_behind(lost: _Lost, made: Optional[datetime], role: Role) -> Role:
    """The role that decides about something made at `made`, given the one they have now.

    A role that was taken and given back before this work was done was still taken, so what they had by
    then stays gone. Only an edition that records its own roles can tell.
    """
    lowest_role_since = current_edition().lowest_role_since
    if lowest_role_since is None:
        return role
    recorded = aware(lost.requested_at)
    lowest = await lowest_role_since(lost.email, max(made or recorded, recorded))
    return role if lowest is None else min(role, lowest, key=ROLE_HIERARCHY.__getitem__)


def _older_than_the_place(metadata: Mapping[str, Any], lost: _Lost) -> bool:
    """Whether they had this key or certificate before they joined the organization. An unknown age is not older.

    It says nothing about where they had it from. A certificate from an organization that has since
    given the cluster away stays while they run any other one that holds it.
    """
    made = _made(metadata)
    return lost.member_since is not None and made is not None and made < aware(lost.member_since)


def _only_opens(metadata: Mapping[str, Any], email: str, cluster_id: str) -> bool:
    return _opens(metadata, email, cluster_id) and all(
        grant.get("cluster_id") in (cluster_id, None) for grant in _grants(metadata)
    )


@dataclass
class _Stores:
    """Every API key and My Keys certificate, read once for a whole batch."""

    vault: Any
    keys: List[Dict[str, Any]]
    certificates: List[Dict[str, Any]]
    # One unreadable record could be theirs, so nothing is finished while a list is partial.
    complete: bool


def _read_stores() -> _Stores:
    from app.core.blocking import map_in_threads
    from app.routers.integrations import get_vault_integrations_client
    from app.routers.my_keys import get_vault_keys_client, read_key_roster
    from app.services.key_grant_hygiene import list_key_ids_strict, read_key_metadata_for_report

    vault = get_vault_integrations_client()
    reads = map_in_threads(lambda key_id: read_key_metadata_for_report(vault, key_id), list_key_ids_strict(vault))
    certificates, complete = read_key_roster(
        get_vault_keys_client(), raise_on_store_failure=True, missing_is_gone=True
    )
    return _Stores(
        vault=vault,
        keys=[metadata for metadata, _failure in reads if metadata is not None],
        certificates=certificates,
        complete=complete and all(failure in (None, "missing") for _metadata, failure in reads),
    )


async def _claim(session_maker: Callable[[], Any], email: Optional[str]) -> List[_Lost]:
    """Lease what is due, or what is new of one person whose removal has just finished."""
    moment = now()
    async with session_maker() as db:
        rows = (await db.execute(
            select(AccessEnding)
            .where(
                AccessEnding.state.in_((WAITING, KEPT)),
                or_(AccessEnding.lease_until.is_(None), AccessEnding.lease_until < moment),
                and_(AccessEnding.user_email == email, AccessEnding.attempts == 0)
                if email else AccessEnding.next_attempt_at <= moment,
            )
            .order_by(AccessEnding.next_attempt_at, AccessEnding.id)
            .limit(BATCH)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )).scalars().all()
        for row in rows:
            row.locked_by, row.lease_until = f"{WORKER_ID}:{token_hex(8)}", moment + LEASE
            row.last_attempt_at, row.attempts = moment, row.attempts + 1
        claimed = [
            _Lost(
                row.id, row.locked_by, row.cluster_id, row.user_email, row.organization_id,
                row.requested_by, row.requested_at, row.member_since, row.only_bought,
            )
            for row in rows
        ]
        await db.commit()
    return claimed


async def _connections(db: Any, key_ids: Iterable[str]) -> Dict[str, Tuple[Set[int], Optional[int]]]:
    """The keys among these that connect organizations to OrcaHub: which ones, and the key's home, the
    seller's own organization, once a sale proves it."""
    from app.services.cluster_parties import proven_homes
    from app.services.integration_key_ownership import owned_by_keys

    owned = await owned_by_keys(db, key_ids)
    homes = await proven_homes(db, owned) if owned else {}
    return {key: ({org for org, _slug in organizations}, homes.get(key)) for key, organizations in owned.items()}


def _name(outcome: _Outcome, lost: _Lost, metadata: Mapping[str, Any], home: Optional[int]) -> None:
    """important: only the partners of the key's home may rotate it, so only they and Administrators read
    its name (integration_key_ownership.keys_whose_home_the_user_partners). To a buyer it is somebody
    else's key, and before the first sale nothing tells the two apart."""
    name = str(metadata.get("name") or metadata.get("app_name") or metadata["id"])
    (outcome.here if home is not None and home == lost.organization_id else outcome.elsewhere).append(name)


def _why(lost: _Lost) -> Dict[str, Any]:
    return {"reason": "access_ended", "member": lost.email, "removed_by": lost.requested_by, "cluster_id": lost.cluster_id}


async def _end_key(
    session_maker: Callable[[], Any], vault: Any, lost: _Lost, metadata: Mapping[str, Any], outcome: _Outcome
) -> None:
    """Take this cluster from one key, or revoke it when nothing else is left. A connection key stays and
    is named in `outcome`."""
    from app.routers.integrations import revoke_key_for_a_removal
    from app.services.key_grant_hygiene import apply_cleanup, read_key_metadata

    key_id = str(metadata["id"])
    # Read again: the cluster before this one in the batch may have taken its part of the same key.
    metadata = await asyncio.to_thread(read_key_metadata, vault, key_id)
    if not _opens(metadata, lost.email, lost.cluster_id):
        return
    async with session_maker() as db:
        owned, home = (await _connections(db, [key_id])).get(key_id, (set(), None))
        if owned and (await db.execute(
            select(OrganizationCluster.id).where(
                OrganizationCluster.cluster_id == lost.cluster_id, OrganizationCluster.organization_id.in_(sorted(owned))
            ).limit(1)
        )).first():
            _name(outcome, lost, metadata, home)
            return
        elsewhere = {grant.get("cluster_id") for grant in _grants(metadata)} - {lost.cluster_id, None}
        if owned or elsewhere:
            await apply_cleanup(
                db, vault, key_id, lambda grant: grant.get("cluster_id") == lost.cluster_id,
                reason="access_ended", may_empty=True, details=_why(lost), organization_id=lost.organization_id,
                still=lambda current: _opens(current, lost.email, lost.cluster_id),
            )
        else:
            await revoke_key_for_a_removal(
                db, vault, key_id, still=lambda current: _only_opens(current, lost.email, lost.cluster_id),
                details=_why(lost), organization_id=lost.organization_id,
            )


async def _end_certificate(session_maker: Callable[[], Any], lost: _Lost, metadata: Mapping[str, Any]) -> None:
    from app.routers.my_keys import get_vault_keys_client, remove_key
    from app.services.lxd_service import get_lxd_service

    async with session_maker() as db:
        await remove_key(
            db, get_lxd_service(), get_vault_keys_client(), str(metadata["id"]), dict(metadata),
            deleted_by=lost.requested_by, system=True, details=_why(lost), organization_id=lost.organization_id,
        )


def _opens_nothing(metadata: Mapping[str, Any], email: str) -> bool:
    return _in_use_by(metadata, email) and not any(grant.get("cluster_id") for grant in _grants(metadata))


async def _end_keys_without_a_cluster(session_maker: Callable[[], Any], lost: _Lost, stores: _Stores) -> _Outcome:
    """Revoke the keys that open no cluster yet, unless this person could still make one. Whoever gave
    such a key a cluster later would give it to them."""
    from app.routers.integrations import revoke_key_for_a_removal

    keys = {str(metadata["id"]): metadata for metadata in stores.keys if _opens_nothing(metadata, lost.email)}
    if not keys:
        return _Outcome(DONE)
    async with session_maker() as db:
        connecting = await _connections(db, keys)
    keys = {key_id: metadata for key_id, metadata in keys.items() if key_id not in connecting}
    if not keys:
        return _Outcome(DONE)
    role = await maker_rights.role_now(lost.email)
    if role is None:
        return _Outcome(WAITING, ROLE_UNKNOWN)
    details = {name: value for name, value in _why(lost).items() if name != "cluster_id"}
    outcome = _Outcome(DONE)
    for key_id, metadata in keys.items():
        if await _role_behind(lost, _made(metadata), role) != Role.TENANT:
            continue
        try:
            async with session_maker() as db:
                await revoke_key_for_a_removal(
                    db, stores.vault, key_id, still=lambda current: _opens_nothing(current, lost.email),
                    details=details, organization_id=None,
                )
        except Exception as exc:  # noqa: BLE001 - one key must not keep the others alive
            logger.warning("Could not end API key %s after a removal: %s", key_id, type(exc).__name__)
            outcome = _Outcome(WAITING, KEY_STORE_UNAVAILABLE)
    return outcome


async def _suspend_own_add_ons(session_maker: Callable[[], Any], lost: _Lost) -> _Outcome:
    """Stop the add-ons they both publish and installed where they can no longer run them, since the
    server behind such an add-on is theirs. In one organization, or in every one after a role was taken."""
    from app.models.extension_models import Extension, ExtensionInstallation
    from app.services.extension_install import set_install_status

    if lost.organization_id is None and not lost.role_taken:
        return _Outcome(DONE)  # The organization is gone, and its add-ons with it.
    runs_it = or_(
        exists().where(
            OrganizationMember.organization_id == ExtensionInstallation.organization_id,
            func.lower(OrganizationMember.user_email) == lost.email, OrganizationMember.role.in_(RUNNING_ROLES),
        ),
        exists().where(
            Organization.id == ExtensionInstallation.organization_id,
            func.lower(Organization.created_by) == lost.email, Organization.source != "orcahub",
        ),
    )
    query = (
        select(ExtensionInstallation, runs_it)
        .join(Extension, Extension.id == ExtensionInstallation.extension_id)
        .where(
            ExtensionInstallation.status == "active",
            func.lower(ExtensionInstallation.installed_by) == lost.email,
            func.lower(Extension.owner_email) == lost.email,
        )
    )
    if lost.organization_id is not None:
        query = query.where(ExtensionInstallation.organization_id == lost.organization_id)
    async with session_maker() as db:
        installs = (await db.execute(query)).all()
        if not installs:
            return _Outcome(DONE)
        role = await maker_rights.role_now(lost.email)
        if role is None:
            return _Outcome(WAITING, ROLE_UNKNOWN)
        for install, still_runs in installs:
            behind = await _role_behind(lost, aware(install.created_at), role)
            if behind == Role.ADMIN or (behind == Role.PARTNER and still_runs):
                continue
            install_id, organization_id = install.id, install.organization_id
            await set_install_status(
                db, install=install, status="suspended", actor=lost.requested_by,
                reason="The person who installed and publishes this add-on no longer runs the organization.",
            )
            activity_logger.log_activity(
                action="extension.install.suspend", target_type="extension_install", target_id=str(install_id),
                target_organization_id=organization_id, details=_why(lost), system=True,
            )
    return _Outcome(DONE)


def _theirs(stores: _Stores, email: str) -> Dict[str, Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
    """The live API keys and the certificates of one person, by cluster."""
    found: Dict[str, Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]] = {}
    for metadata in stores.keys:
        for cluster_id in sorted({str(grant.get("cluster_id") or "") for grant in _grants(metadata)} - {""}):
            if _opens(metadata, email, cluster_id):
                found.setdefault(cluster_id, ([], []))[0].append(metadata)
    for metadata in stores.certificates:
        if metadata.get("node") and _same(metadata.get("owner_email"), email):
            found.setdefault(str(metadata["node"]), ([], []))[1].append(metadata)
    return found


async def _find_everything(session_maker: Callable[[], Any], lost: _Lost, stores: _Stores) -> None:
    """Give every cluster this person made something for a row of its own."""
    clusters = set(_theirs(stores, lost.email))
    async with session_maker() as db:
        await _hold_person(db, lost.email)
        # An organization's row that is still open does the same work, and its partners can read about it.
        covered = (await db.execute(
            select(AccessEnding.cluster_id).where(
                AccessEnding.user_email == lost.email,
                AccessEnding.member_since.is_(None),
                or_(AccessEnding.organization_id.is_(None), AccessEnding.state != DONE),
            )
        )).scalars().all()
        rows: _Rows = {(cluster_id, lost.email, None): (None, False) for cluster_id in clusters - set(covered)}
        if rows:
            await _write(db, rows, by=lost.requested_by, at=lost.requested_at, wait=timedelta())
        await db.commit()
    if rows:
        kick()


async def _name_connection_keys(session_maker: Callable[[], Any], lost: _Lost, stores: _Stores) -> _Outcome:
    """The keys whose secret they know and that connect an organization they do not run to OrcaHub. With
    such a key they could add themselves again, whatever clusters it opens."""
    outcome = _Outcome(DONE)
    keys = {str(metadata["id"]): metadata for metadata in stores.keys if _in_use_by(metadata, lost.email)}
    async with session_maker() as db:
        connecting = await _connections(db, keys)
        if not connecting:
            return outcome
        role = await maker_rights.role_now(lost.email)
        if role is None:
            return _Outcome(WAITING, ROLE_UNKNOWN)
        if role == Role.ADMIN:
            return outcome
        runs = set() if role != Role.PARTNER else set((await db.execute(
            select(OrganizationMember.organization_id).where(
                func.lower(OrganizationMember.user_email) == lost.email, OrganizationMember.role.in_(RUNNING_ROLES)
            )
        )).scalars().all())
    for key_id, (owned, home) in connecting.items():
        # A partner of a buyer does not run the seller, whose key owns the buyer's organization too. Without
        # a proven home any of them could be the buyer's.
        if not (owned if home is None else {home}) <= runs:
            _name(outcome, lost, keys[key_id], home)
    if outcome.here or outcome.elsewhere:
        outcome.state, outcome.reason = KEPT, CONNECTION_KEY
    return outcome


async def _end_late_requests(session_maker: Callable[[], Any], lost: _Lost) -> _Outcome:
    """End what a session that was still open asked for after their requests had been read. Somebody may
    even have answered it by now."""
    async with session_maker() as db:
        requests = await role_ended.hold_requests(db, lost.email)
        if not requests:
            return _Outcome(DONE)
        role = await maker_rights.role_now(lost.email)
        if role is None:
            return _Outcome(WAITING, ROLE_UNKNOWN)
        late = [row for row in requests if await _role_behind(lost, aware(row.created_at), role) == Role.TENANT]
        if not late:
            return _Outcome(DONE)
        ended = await role_ended.end_all(db, lost.email, late, late=True)
        await db.commit()
    role_ended.log_ended(lost.email, ended)
    return _Outcome(DONE)


async def _end_the_rest(session_maker: Callable[[], Any], lost: _Lost, stores: _Stores) -> _Outcome:
    """What is not about one cluster. Every part is tried, whatever the one before it answered."""
    empty = late = _Outcome(DONE)
    if lost.role_taken:
        await _find_everything(session_maker, lost, stores)
        empty = await _end_keys_without_a_cluster(session_maker, lost, stores)
        late = await _end_late_requests(session_maker, lost)
    outcome = await _name_connection_keys(session_maker, lost, stores)
    add_ons = await _suspend_own_add_ons(session_maker, lost)
    trouble = None if stores.complete else KEY_STORE_UNAVAILABLE
    for part in (outcome, empty, late, add_ons):
        if part.state == WAITING:
            trouble = trouble or part.reason
    if trouble:
        outcome.state, outcome.reason = WAITING, trouble
    return outcome


async def _by_the_role_behind(
    lost: _Lost, made: List[Dict[str, Any]], role: Role
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """What a Partner has to reach the cluster for, and what ends whatever they reach. An
    Administrator's own is in neither."""
    behind = [(metadata, await _role_behind(lost, _made(metadata), role)) for metadata in made]
    return tuple([metadata for metadata, was in behind if was == wanted] for wanted in (Role.PARTNER, Role.TENANT))


async def _end(session_maker: Callable[[], Any], lost: _Lost, stores: _Stores) -> _Outcome:
    if lost.cluster_id == EVERYTHING:
        return await _end_the_rest(session_maker, lost, stores)

    outcome = _Outcome(DONE) if stores.complete else _Outcome(WAITING, KEY_STORE_UNAVAILABLE)
    keys, certificates = _theirs(stores, lost.email).get(lost.cluster_id, ([], []))
    if lost.only_bought:
        keys = [metadata for metadata in keys if not _older_than_the_place(metadata, lost)]
        certificates = [metadata for metadata in certificates if not _older_than_the_place(metadata, lost)]
    if not keys and not certificates:
        return outcome
    role = await maker_rights.role_now(lost.email)
    if role is None:
        return _Outcome(WAITING, ROLE_UNKNOWN)
    keys, sure_keys = await _by_the_role_behind(lost, keys, role)
    certificates, sure_certificates = await _by_the_role_behind(lost, certificates, role)
    if keys or certificates:
        async with session_maker() as db:
            if await maker_rights.reaches_as_a_partner(db, lost.email, lost.cluster_id):
                keys = []
                runs = await maker_rights.reaches_as_a_partner(db, lost.email, lost.cluster_id, running=True)
                certificates = [
                    metadata for metadata in certificates
                    if not (runs and _older_than_the_place(metadata, lost))
                    and not await maker_rights.may_hold_certificate(db, metadata)
                ]
    keys, certificates = keys + sure_keys, certificates + sure_certificates

    trouble = outcome.reason
    for metadata in keys:
        try:
            await _end_key(session_maker, stores.vault, lost, metadata, outcome)
        except Exception as exc:  # noqa: BLE001 - one key must not keep the others alive
            logger.warning("Could not end API key %s after a removal: %s", metadata.get("id"), type(exc).__name__)
            trouble = KEY_STORE_UNAVAILABLE
    for metadata in certificates:
        try:
            await _end_certificate(session_maker, lost, metadata)
        except HTTPException as exc:
            unregistered = isinstance(exc.detail, dict) and exc.detail.get("error") == CLUSTER_UNREGISTERED
            trouble = CLUSTER_UNREGISTERED if unregistered else CLUSTER_UNREACHABLE
            logger.warning("Certificate %s stays on %s for now: %s", metadata.get("id"), lost.cluster_id, exc.status_code)
            break  # The same cluster would time out for each of the others.
        except Exception as exc:  # noqa: BLE001 - asked again later
            trouble = trouble or KEY_STORE_UNAVAILABLE
            logger.warning("Could not end certificate %s: %s", metadata.get("id"), type(exc).__name__)
    if trouble:
        outcome.state, outcome.reason = WAITING, trouble
    elif outcome.here or outcome.elsewhere:
        outcome.state, outcome.reason = KEPT, CONNECTION_KEY
    return outcome


async def _settle(session_maker: Callable[[], Any], lost: _Lost, outcome: _Outcome) -> None:
    moment = now()
    async with session_maker() as db:
        row = (await db.execute(
            select(AccessEnding)
            .where(AccessEnding.id == lost.id, AccessEnding.locked_by == lost.lock)
            .with_for_update()
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        # A newer removal of the same person took the row over, so this answer is about the old one.
        if row is not None:
            looks = (aware(row.requested_at) + after for after in LOOK_AGAIN_AFTER)
            next_look = next((look for look in looks if look > moment), None)
            row.locked_by = row.lease_until = None
            row.state, row.reason = outcome.state, outcome.reason
            kept = {"here": sorted(outcome.here), "elsewhere": sorted(outcome.elsewhere)}
            row.kept_keys = json.dumps(kept) if outcome.here or outcome.elsewhere else None
            if outcome.state == KEPT:
                row.next_attempt_at = moment + KEPT_CHECK
            elif outcome.state == WAITING:
                row.next_attempt_at = moment + timedelta(seconds=BACKOFF[min(row.attempts, len(BACKOFF)) - 1])
            elif next_look is not None:
                row.state, row.next_attempt_at = WAITING, next_look
            else:
                row.settled_at, row.next_attempt_at = moment, None
        await db.commit()


async def sweep(session_maker: Callable[[], Any], email: Optional[str] = None) -> int:
    """End what is due. Returns how many were looked at."""
    claimed = await _claim(session_maker, email)
    if not claimed:
        return 0
    # A key that stays is held to what its maker still has. Every worker remembers that limit for a while.
    for cluster_id in {lost.cluster_id for lost in claimed} - {EVERYTHING}:
        forget_cluster_bounds(cluster_id)
    try:
        stores = await asyncio.to_thread(_read_stores)
    except Exception as exc:  # noqa: BLE001 - every row waits and is asked again
        logger.warning("Could not read the key store to end keys after a removal: %s", type(exc).__name__)
        stores = None
    for lost in claimed:
        try:
            outcome = await _end(session_maker, lost, stores) if stores else _Outcome(WAITING, KEY_STORE_UNAVAILABLE)
        except Exception as exc:  # noqa: BLE001 - a row is retried, never dropped
            logger.warning("Could not finish the removal of somebody from %s: %s", lost.cluster_id, type(exc).__name__)
            outcome = _Outcome(WAITING, KEY_STORE_UNAVAILABLE)
        await _settle(session_maker, lost, outcome)
    return len(claimed)


class Entry(BaseModel):
    """One removed person in one organization, and what of theirs has not ended."""

    user_email: str
    # None once the organization itself is deleted.
    organization_id: Optional[int]
    organization_name: Optional[str]
    # waiting: Orcastra is still at it, and `reason` says what does not answer (none: no trouble so far).
    # kept: `keys` connect the organization to OrcaHub and stay until their secret is replaced.
    state: str
    reason: Optional[str]
    clusters: List[str]
    keys: List[str]
    requested_at: datetime


async def unfinished(db: Any, organizations: Optional[Iterable[int]] = None) -> List[Entry]:
    """What has not ended, newest first: everywhere for an Administrator, or in `organizations` only.

    important: whoever runs an organization reads nothing of a key that connects another one.
    """
    query = (
        select(AccessEnding, Organization.name)
        .outerjoin(Organization, Organization.id == AccessEnding.organization_id)
        .where(AccessEnding.state != DONE)
        .order_by(AccessEnding.requested_at.desc(), AccessEnding.cluster_id)
    )
    if organizations is not None:
        query = query.where(AccessEnding.organization_id.in_(sorted(organizations)))
    def about(row: Any) -> Tuple[Any, ...]:
        return row.user_email, row.organization_id, row.state, row.reason

    rows = (await db.execute(query)).all()
    # Somebody removed from three organizations still knows one secret: it is named once, where it belongs.
    named: Dict[Tuple[str, str], Tuple[Any, ...]] = {}
    for part in ("here", "elsewhere") if organizations is None else ("here",):
        for row, _name_of_it in rows:
            for key in json.loads(row.kept_keys or "{}").get(part, []) if row.state == KEPT else []:
                named.setdefault((row.user_email, key), about(row))
    entries: Dict[Tuple[Any, ...], Entry] = {}
    for row, name in rows:
        # Only the later looks are left, or there is nothing to name a cluster by.
        if not row.reason and (row.attempts or row.cluster_id == EVERYTHING):
            continue
        keys = {key for (email, key), where in named.items() if email == row.user_email and where == about(row)}
        if row.state == KEPT and not keys:
            continue
        # One key can connect an organization with many clusters: that is one thing to do, not many.
        entry = entries.setdefault(about(row), Entry(
            user_email=row.user_email, organization_id=row.organization_id, organization_name=name,
            state=row.state, reason=row.reason, clusters=[], keys=[], requested_at=row.requested_at,
        ))
        if row.cluster_id != EVERYTHING:
            entry.clusters.append(row.cluster_id)
        entry.keys = sorted(keys)
    return list(entries.values())


async def prune(session_maker: Callable[[], Any]) -> None:
    async with session_maker() as db:
        await db.execute(
            delete(AccessEnding)
            .where(AccessEnding.state == DONE, AccessEnding.settled_at < now() - KEEP_DONE)
            .execution_options(synchronize_session=False)
        )
        await db.commit()


_task: Optional[asyncio.Task] = None
_wake: Optional[asyncio.Event] = None
_at_once: Set[str] = set()


def kick(email: Optional[str] = None) -> None:
    """Start now rather than at the next tick. `email`: this person's removal is complete, role included."""
    if _wake is None:
        return
    if email:
        _at_once.add(email.strip().lower())
    _wake.set()


async def _loop(session_maker: Callable[[], Any], interval: float) -> None:
    assert _wake is not None
    await asyncio.sleep(random.uniform(0, interval))
    ticks = 0
    while True:
        _wake.clear()
        people = [_at_once.pop() for _ in range(len(_at_once))]
        try:
            for email in people:
                while await sweep(session_maker, email) == BATCH:
                    pass
            while await sweep(session_maker) == BATCH:
                pass
            if ticks % HOUSEKEEPING_EVERY_TICKS == 0:
                await prune(session_maker)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a database blip must not end the loop
            logger.warning("Ending the keys of removed people failed; it is tried again", exc_info=True)
        ticks += 1
        try:
            await asyncio.wait_for(_wake.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def start_ended_access_loop(session_maker: Callable[[], Any], interval: float = TICK_SECONDS) -> None:
    """A loop of its own: a cluster that does not answer must not hold up approvals and removals."""
    global _task, _wake
    if _task is None or _task.done():
        _wake = asyncio.Event()
        _task = asyncio.get_running_loop().create_task(_loop(session_maker, interval))


async def stop_ended_access_loop() -> None:
    global _task, _wake
    task, _task, _wake = _task, None, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
