"""Send a removal made here to OrcaHub until it answers, and keep the person out meanwhile.

OrcaHub keeps the members of the organizations it manages and sends its list again every few minutes.
A removal it did not receive would come back with the next list, so it is stored in the transaction
that removes the person and sent until OrcaHub answers. While it waits, neither a member list nor a
purchase from OrcaHub lets that person back into that organization.

important: OrcaHub's list still wins. A removal it refuses several times, for example of a Partner,
stops waiting: the person can come back, and User Groups says why.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from datetime import datetime, timedelta
from secrets import token_hex
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select

from app.models.cluster_access_models import ClusterViewer
from app.models.db_models import Organization
from app.models.member_removal_models import REFUSED, TAKEN, WAITING, MemberRemoval
from app.services import ended_access
from app.services.activity_logger import get_activity_logger
from app.services.cluster_access.common import aware, now
from app.services.orcahub_sync import NOT_MANAGED, MemberPush, push_removal
from app.services.organization_owners import owners_of
from app.services.shared_cluster_audit import _dialect_name

logger = logging.getLogger(__name__)
activity_logger = get_activity_logger()

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
BATCH = 8
# Longer than five owner keys, each a slow credential read and a slow answer.
LEASE = timedelta(minutes=5)
BACKOFF = (10, 30, 120, 300, 900, 1800)
# The request that removed someone sends it first; the sweep takes over when that request ended early.
FIRST_SEND_BY_THE_REQUEST = timedelta(seconds=30)
# OrcaHub reports a rule and a passing error of its own the same way, so one refusal is not final.
REFUSALS_THAT_COUNT = 5
# OrcaHub writes a list or a grant before it sends it, so one written just before it took a removal
# can still arrive after it.
ON_ITS_WAY = timedelta(seconds=60)
# A list or grant that names them was running when OrcaHub took the removal: longer than any of those.
KEEP_TAKEN = timedelta(hours=1)
KEEP_REFUSED = timedelta(days=7)

NOT_TAKEN_YET = (
    "OrcaHub has not taken this removal yet. Orcastra keeps sending it, and they stay out of the "
    "organization until it does."
)


async def hold_rosters(db: Any, organization_ids: Iterable[int]) -> None:
    """Keep removals and OrcaHub's lists of these organizations apart until the caller commits.

    important: take it before reading `kept_out`, and before a member row is touched. Without it a
    list read before a removal could still be written after it, and the person would be back. The
    organizations' own rows come first, as in a claim or a deletion, or the two would deadlock.
    """
    ordered = sorted(set(organization_ids))
    if not ordered or _dialect_name(db) != "postgresql":
        return
    await db.execute(
        select(Organization.id).where(Organization.id.in_(ordered)).order_by(Organization.id)
        .with_for_update(read=True, key_share=True)
    )
    for organization_id in ordered:
        await db.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"member-roster:{organization_id}", 0)))
        )


async def record(
    db: Any, removed: Iterable[ended_access.Left], *, by: Optional[str], role_change_follows: bool = False
) -> List[int]:
    """End what these members had, by organization and address, and store the removal where OrcaHub
    manages the organization. The caller commits it with the removal, then calls ended_access.kick.

    important: the address as the row spelled it, not as somebody typed it. OrcaHub compares letter
    case, and answers a spelling it does not know as if the person were gone.
    """
    removed = list(removed)
    await end_what_it_gave(db, removed, by=by, role_change_follows=role_change_follows)
    spelled: Dict[int, str] = {}
    for organization_id, address, _joined_at in sorted(removed, key=lambda row: row[1] == row[1].lower()):
        spelled[organization_id] = address
    if not spelled:
        return []
    managed = (await db.execute(
        select(Organization.id).where(
            Organization.id.in_(sorted(spelled)),
            Organization.source == "orcahub",
            Organization.api_key_id.isnot(None),
            Organization.external_id.isnot(None),
        )
    )).scalars().all()
    rows, moment = [], now()
    for organization_id in sorted(managed):
        row = await _row(db, organization_id, spelled[organization_id])
        if row is None:
            row = MemberRemoval(organization_id=organization_id)
            db.add(row)
        row.user_email = spelled[organization_id]
        row.state, row.requested_by, row.requested_at = WAITING, by or "unknown", moment
        row.attempts = row.refusals = 0
        row.last_attempt_at = row.settled_at = row.locked_by = row.lease_until = None
        row.next_attempt_at = moment + FIRST_SEND_BY_THE_REQUEST
        rows.append(row)
    await db.flush()
    return [row.id for row in rows]


async def end_what_it_gave(
    db: Any, removed: Iterable[ended_access.Left], *, by: Optional[str], role_change_follows: bool = False
) -> None:
    """End what these organizations gave the people who leave them: View Only, and the keys and
    certificates made there. The caller commits it with the removal.

    important: a View Only grant sleeps while its holder is a member, so it would open the cluster again
    right after the removal.
    """
    removed = list(removed)
    await ended_access.record(db, removed, by=by, role_change_follows=role_change_follows)
    for organization_id, address, _joined_at in removed:
        await db.execute(delete(ClusterViewer).where(
            ClusterViewer.organization_id == organization_id,
            func.lower(ClusterViewer.user_email) == address.strip().lower(),
        ))


async def _row(db: Any, organization_id: int, user_email: str) -> Optional[MemberRemoval]:
    return (await db.execute(
        select(MemberRemoval)
        .where(
            MemberRemoval.organization_id == organization_id,
            func.lower(MemberRemoval.user_email) == user_email.strip().lower(),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def kept_out(
    db: Any, organization_id: int, emails: Iterable[str], *, since: Optional[datetime] = None
) -> Set[str]:
    """Which of these addresses, in lower case, a list or grant received at `since` must not bring back.

    Those OrcaHub has not removed yet, and those it removed too recently for the caller to know.
    """
    wanted = {email.strip().lower() for email in emails}
    if not wanted:
        return set()
    address = func.lower(MemberRemoval.user_email)
    return set((await db.execute(
        select(address).where(
            MemberRemoval.organization_id == organization_id,
            address.in_(sorted(wanted)),
            or_(
                MemberRemoval.state == WAITING,
                and_(MemberRemoval.state == TAKEN, MemberRemoval.settled_at > (since or now()) - ON_ITS_WAY),
            ),
        )
    )).scalars().all())


async def send_soon(db: Any, organization_id: int, user_email: str) -> None:
    """OrcaHub just called, so it is up: do not wait out a long pause.

    important: not once it refused. Its lists would use up the refusals that end the wait in seconds.
    """
    row = await _row(db, organization_id, user_email)
    if row is not None and row.state == WAITING and row.refusals == 0:
        row.next_attempt_at = now()


async def forget(db: Any, organization_id: int, user_email: str) -> None:
    """OrcaHub no longer has them, so there is nothing left to send. A send under way keeps its lease.

    important: a row already taken keeps its time. OrcaHub may repeat a removal in every list, and
    each would hold back the same person's new invitation once more.
    """
    row = await _row(db, organization_id, user_email)
    if row is not None and row.state != TAKEN:
        row.state, row.settled_at, row.next_attempt_at = TAKEN, now(), None


async def removed_after(db: Any, organization_id: int, user_email: str, moment: datetime) -> bool:
    """Whether they were removed from this organization later than `moment`, and nobody undid it."""
    row = await _row(db, organization_id, user_email)
    return row is not None and row.state != REFUSED and aware(row.requested_at) > moment


async def cancel(db: Any, organization_id: int, user_email: str) -> bool:
    """Somebody lets the person in again. Refused while the removal is on its way to OrcaHub.

    Returns whether a removal was still waiting.
    """
    row = await _row(db, organization_id, user_email)
    if row is None:
        return False
    lease = aware(row.lease_until)
    if lease is not None and lease > now():
        # important: OrcaHub could apply the removal after the addition that follows this.
        raise HTTPException(status_code=409, detail={
            "error": "member_removal_in_progress",
            "message": "OrcaHub is being told right now that this person was removed. Try again in a minute.",
        })
    waiting = row.state == WAITING
    await db.delete(row)
    return waiting


async def _claim(db: Any, limit: int, *criteria: Any) -> List[MemberRemoval]:
    """Lease rows so that one worker sends each. A lease a dead worker left runs out."""
    moment = now()
    rows = (await db.execute(
        select(MemberRemoval)
        .where(
            MemberRemoval.state == WAITING,
            or_(MemberRemoval.lease_until.is_(None), MemberRemoval.lease_until < moment),
            *criteria,
        )
        .order_by(MemberRemoval.next_attempt_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )).scalars().all()
    for row in rows:
        row.locked_by, row.lease_until = f"{WORKER_ID}:{token_hex(8)}", moment + LEASE
        row.last_attempt_at, row.attempts = moment, row.attempts + 1
    return list(rows)


async def _send(db: Any, limit: int, *criteria: Any) -> List[MemberPush]:
    """Send the matching removals side by side. No transaction is open while OrcaHub is called."""
    rows = await _claim(db, limit, *criteria)
    if not rows:
        await db.commit()
        return []
    organization_ids = sorted({row.organization_id for row in rows})
    organizations = {
        org.id: org
        for org in (await db.execute(select(Organization).where(Organization.id.in_(organization_ids)))).scalars()
    }
    owners = await owners_of(db, organization_ids)
    sent = [(row.id, row.locked_by, row.organization_id, row.user_email) for row in rows]
    await db.commit()

    pushes = await asyncio.gather(*(
        push_removal(organizations[org_id], [key.api_key_id for key in owners.get(org_id, [])], email)
        for _id, _lock, org_id, email in sent
    ))
    for (row_id, lock, _org_id, _email), push in zip(sent, pushes):
        row = (await db.execute(
            select(MemberRemoval)
            .where(MemberRemoval.id == row_id, MemberRemoval.locked_by == lock)
            .with_for_update()
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()
        if row is not None:
            await _settle(db, row, push)
        await db.commit()
    return list(pushes)


def _done(push: MemberPush) -> bool:
    """OrcaHub took it, or never had them. An answer nobody could read is not one."""
    return push.delivered and push.note is None


async def _settle(db: Any, row: MemberRemoval, push: MemberPush) -> None:
    row.locked_by = row.lease_until = None
    if row.state != WAITING:
        return None
    if push == NOT_MANAGED:
        # The organization was disconnected from OrcaHub meanwhile, so no list of it arrives either.
        return await db.delete(row)
    if _done(push):
        row.state, row.settled_at, row.next_attempt_at = TAKEN, now(), None
        return _log(row, "organization.member.remove_delivered")
    if push.refused:
        row.refusals += 1
        if row.refusals >= REFUSALS_THAT_COUNT:
            row.state, row.settled_at, row.next_attempt_at = REFUSED, now(), None
            return _log(row, "organization.member.remove_delivered", refused=True)
    row.next_attempt_at = now() + timedelta(seconds=BACKOFF[min(row.attempts, len(BACKOFF)) - 1])


def _log(row: MemberRemoval, action: str, *, refused: bool = False) -> None:
    activity_logger.log_activity(
        action=action,
        target_type="organization",
        target_id=str(row.organization_id),
        target_organization_id=row.organization_id,
        result="failure" if refused else "success",
        error_code="REFUSED_BY_ORCAHUB" if refused else None,
        error_message="OrcaHub refused to remove this member" if refused else None,
        details={"member": row.user_email, "removed_by": row.requested_by, "attempts": row.attempts},
        system=True,
    )


def log_removed(user_email: str, organization_ids: Iterable[int]) -> None:
    """One record for each organization somebody was just removed from, under the caller's name."""
    for organization_id in sorted(set(organization_ids)):
        activity_logger.log_activity(
            action="organization.member.remove",
            target_type="organization",
            target_id=str(organization_id),
            target_organization_id=organization_id,
            details={"member": user_email},
        )


def log_let_in(
    user_email: str, organization_id: int, role: str, *, was: Optional[str] = None, removal_cancelled: bool = False
) -> None:
    """One record of who gave somebody a place in an organization, or another role there."""
    details = {"member": user_email, "role": role}
    if was is not None:
        details["previous_role"] = was
    if removal_cancelled:
        details["removal_cancelled"] = True
    activity_logger.log_activity(
        action="organization.member.add" if was is None else "organization.member.role",
        target_type="organization",
        target_id=str(organization_id),
        target_organization_id=organization_id,
        details=details,
    )


async def send_now(db: Any, removal_ids: Sequence[int]) -> Optional[str]:
    """Send removals just recorded. Returns one sentence for the person who made them, or None."""
    if not removal_ids:
        return None
    pushes = await _send(db, len(removal_ids), MemberRemoval.id.in_(removal_ids))
    if len(pushes) < len(removal_ids) or any(not _done(push) and not push.refused for push in pushes):
        return NOT_TAKEN_YET
    return next((push.note for push in pushes if push.note), None)


async def sweep(session_maker: Callable[[], Any]) -> int:
    """Send what is due. Returns how many were sent."""
    async with session_maker() as db:
        return len(await _send(db, BATCH, MemberRemoval.next_attempt_at <= now()))


async def prune(session_maker: Callable[[], Any]) -> None:
    async with session_maker() as db:
        await db.execute(
            delete(MemberRemoval)
            .where(or_(
                and_(MemberRemoval.state == TAKEN, MemberRemoval.settled_at < now() - KEEP_TAKEN),
                and_(MemberRemoval.state == REFUSED, MemberRemoval.settled_at < now() - KEEP_REFUSED),
            ))
            .execution_options(synchronize_session=False)
        )
        await db.commit()
