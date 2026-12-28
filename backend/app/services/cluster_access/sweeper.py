"""Carry approved requests to OrcaHub, wait for the member row, and end what nobody answered.

The same loop sends removals OrcaHub has not taken yet (services/member_removals.py).

Every worker runs this loop. A row is leased with FOR UPDATE SKIP LOCKED, so one worker sends it, and a
lease a dead worker left runs out. Nothing is held open while OrcaHub is called: the answer is applied
only when the row is still the one that was sent, because a person may have closed it meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import socket
from datetime import datetime, timedelta
from secrets import token_hex
from typing import Any, Callable, Optional

from sqlalchemy import and_, delete, exists, or_, select, update

from app.models.cluster_access_models import FULL, OPEN_STATES, VIEW, ClusterAccessRequest, ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.services.activity_logger import get_activity_logger
from app.services import member_removals
from app.services.cluster_access import delivery
from app.services.cluster_access.common import (
    aware, end_view_of_the_account_that_asked, identity_changed, member_role, now,
)
from app.services.cluster_access.holders import holders_of
from app.services.cluster_generations import active_registration
from app.services.cluster_parties import RUNNING_ROLES
from app.services.organization_owners import owner_key_ids

logger = logging.getLogger(__name__)
activity_logger = get_activity_logger()

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{token_hex(4)}"
TICK_SECONDS = 10.0
BATCH = 8
# Longer than five owner keys, each a slow credential read and a slow answer.
LEASE = timedelta(minutes=5)
BACKOFF = (10, 30, 120, 300, 900, 1800)
GIVE_UP_AFTER = timedelta(hours=24)
WAIT_CHECK = timedelta(seconds=15)
INVITATION_CHECK = timedelta(minutes=1)
# OrcaHub always sends the date; this only bounds an answer without one.
INVITATION_VALID_FOR = timedelta(days=14)
FAILED_CLOSES_AFTER = timedelta(days=14)
KEEP_FINISHED = timedelta(days=90)
HOUSEKEEPING_EVERY_TICKS = 360

_task: Optional[asyncio.Task] = None
_wake: Optional[asyncio.Event] = None


def kick() -> None:
    """Deliver now rather than at the next tick."""
    if _wake is not None:
        _wake.set()


async def _claim(session_maker: Callable[[], Any]) -> Optional[str]:
    """Lease one due row. One at a time, so a slow app never outlasts the lease of a row behind it."""
    moment = now()
    async with session_maker() as db:
        row = (await db.execute(
            select(ClusterAccessRequest)
            .where(
                ClusterAccessRequest.state.in_(("delivering", "waiting")),
                ClusterAccessRequest.next_attempt_at <= moment,
                or_(ClusterAccessRequest.lease_until.is_(None), ClusterAccessRequest.lease_until < moment),
            )
            .order_by(ClusterAccessRequest.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )).scalar_one_or_none()
        if row is None:
            return None
        row.locked_by, row.lease_until = WORKER_ID, moment + LEASE
        claimed = row.id
        await db.commit()
    return claimed


async def _held(db: Any, request_id: str) -> Optional[ClusterAccessRequest]:
    """The row, locked, if this worker still holds it and nobody closed it."""
    return (await db.execute(
        select(ClusterAccessRequest)
        .where(
            ClusterAccessRequest.id == request_id,
            ClusterAccessRequest.locked_by == WORKER_ID,
            ClusterAccessRequest.state.in_(("delivering", "waiting")),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def _release(db: Any, row: ClusterAccessRequest, *, check_again: Optional[timedelta] = None) -> None:
    row.next_attempt_at = now() + check_again if check_again is not None else None
    row.locked_by = row.lease_until = None
    await db.commit()


async def _fail(db: Any, row: ClusterAccessRequest, reason: str) -> None:
    row.state, row.reason = "failed", reason
    await _release(db, row)
    activity_logger.log_activity(
        action="cluster.access.approve",
        target_type="cluster",
        target_id=row.cluster_id,
        target_host=row.cluster_id,
        target_organization_id=row.organization_id,
        result="failure",
        error_code=reason.upper(),
        error_message="OrcaHub did not add the member",
        details={"request_id": row.id, "requester": row.requester_email, "approver": row.decided_by},
        system=True,
    )


def _gave_up(row: ClusterAccessRequest, moment: datetime) -> Optional[str]:
    if row.state == "delivering":
        started = aware(row.decided_at) or moment
        # The last attempt may have said more than that nobody answered.
        return row.reason or "not_delivered" if started + GIVE_UP_AFTER <= moment else None
    delivered = aware(row.delivered_at) or moment
    if row.outcome == "invited":
        ends = aware(row.invitation_expires_at) or delivered + INVITATION_VALID_FOR
        return "invitation_expired" if ends <= moment else None
    return "member_not_arrived" if delivered + GIVE_UP_AFTER <= moment else None


async def _advance(session_maker: Callable[[], Any], request_id: str) -> None:
    async with session_maker() as db:
        row = await _held(db, request_id)
        if row is None:
            return
        organization = await db.get(Organization, row.organization_id) if row.organization_id else None
        if organization is None or not organization.external_id or not organization.api_key_id:
            return await _fail(db, row, "not_connected")
        if await identity_changed(db, row):
            await end_view_of_the_account_that_asked(db, row)
            return await _fail(db, row, "identity_changed")
        if await member_role(db, organization.id, row.requester_email) in RUNNING_ROLES:
            return await _complete(db, row)
        if row.decided_at and await member_removals.removed_after(
            db, organization.id, row.requester_email, aware(row.decided_at)
        ):
            return await _fail(db, row, "removed")
        reason = _gave_up(row, now())
        if reason is not None:
            return await _fail(db, row, reason)
        if row.state == "waiting":
            return await _release(
                db, row, check_again=INVITATION_CHECK if row.outcome == "invited" else WAIT_CHECK
            )
        registration = await active_registration(db, row.cluster_id)
        holders = (await holders_of(db, [row.cluster_id])).get(row.cluster_id, [])
        if (
            registration is None or registration.registration_id != row.registration_id
            or organization.id not in {h.organization_id for h in holders}
        ):
            return await _fail(db, row, "cluster_changed")
        row.attempts += 1
        sent_round = row.round
        event = delivery.Event(
            request_id=row.id, round=row.round, cluster_id=row.cluster_id, organization=organization,
            owner_keys=await owner_key_ids(db, organization.id), requester_email=row.requester_email,
            approver_email=row.decided_by or "",
        )
        await db.commit()

    answer = await delivery.send(event)

    async with session_maker() as db:
        row = await _held(db, request_id)
        if row is None or row.state != "delivering" or row.round != sent_round:
            return
        if answer.state == "retry":
            row.reason = answer.reason
            wait = BACKOFF[min(row.attempts, len(BACKOFF)) - 1]
            return await _release(db, row, check_again=timedelta(seconds=wait))
        row.outcome, row.roster_push = answer.outcome, answer.roster_push
        row.invitation_expires_at = answer.invitation_expires_at
        if answer.state == "failed":
            return await _fail(db, row, answer.reason or "requester_not_eligible")
        row.state, row.reason, row.delivered_at = "waiting", None, now()
        await _release(db, row, check_again=WAIT_CHECK)


async def _complete(db: Any, row: ClusterAccessRequest) -> None:
    from app.services.cluster_access.requests import finish_full

    await finish_full(db, row)
    activity_logger.log_activity(
        action="cluster.access.complete",
        target_type="cluster",
        target_id=row.cluster_id,
        target_host=row.cluster_id,
        target_organization_id=row.organization_id,
        details={"request_id": row.id, "requester": row.requester_email, "approver": row.decided_by},
        system=True,
    )


async def sweep_once(session_maker: Callable[[], Any]) -> int:
    """Move due rows on, at most BATCH of them so the loop also gets to its housekeeping."""
    for handled in range(BATCH):
        request_id = await _claim(session_maker)
        if request_id is None:
            return handled
        try:
            await _advance(session_maker, request_id)
        except Exception as exc:  # noqa: BLE001 - one row must never stop the pass; its lease runs out
            logger.warning("Access request %s could not be advanced: %s", request_id, exc, exc_info=True)
    return BATCH


async def settle_arrivals(session_maker: Callable[[], Any]) -> None:
    """Settle requests of people who became partners another way: added by hand, or by OrcaHub after
    this side had given up. Both sides would otherwise go on reading that something is missing."""
    async with session_maker() as db:
        arrived = (await db.execute(
            select(ClusterAccessRequest.id, Organization.id)
            .join(OrganizationCluster, and_(
                OrganizationCluster.cluster_id == ClusterAccessRequest.cluster_id,
                OrganizationCluster.registered_by.is_not(None),
            ))
            .join(Organization, and_(
                Organization.id == OrganizationCluster.organization_id, Organization.is_active.is_(True),
            ))
            .join(OrganizationMember, and_(
                OrganizationMember.organization_id == Organization.id,
                OrganizationMember.user_email == ClusterAccessRequest.requester_email,
                OrganizationMember.role.in_(RUNNING_ROLES),
            ))
            .where(ClusterAccessRequest.state.in_(("pending", "failed")))
            .order_by(Organization.id)
            .limit(BATCH)
        )).all()
        for request_id, organization_id in arrived:
            row = (await db.execute(
                select(ClusterAccessRequest)
                .where(ClusterAccessRequest.id == request_id, ClusterAccessRequest.state.in_(("pending", "failed")))
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )).scalar_one_or_none()
            if row is not None:
                row.level, row.organization_id = FULL, organization_id
                row.decided_at = row.decided_at or now()
                await _complete(db, row)


async def expire_and_prune(session_maker: Callable[[], Any]) -> None:
    """End requests nobody answered or repaired, and drop grants and rows that lead nowhere."""
    moment = now()
    live = exists().where(
        ClusterRegistration.cluster_id == ClusterViewer.cluster_id,
        ClusterRegistration.registration_id == ClusterViewer.registration_id,
        ClusterRegistration.ended_at.is_(None),
    )
    bound = exists().where(
        OrganizationCluster.cluster_id == ClusterViewer.cluster_id,
        OrganizationCluster.registered_by.is_not(None),
        or_(
            OrganizationCluster.organization_id == ClusterViewer.organization_id,
            and_(ClusterViewer.organization_id.is_(None), OrganizationCluster.registered_by == ClusterViewer.registrant),
        ),
    )
    still_looking = exists().where(ClusterViewer.request_id == ClusterAccessRequest.id)
    still_held = exists().where(
        OrganizationCluster.cluster_id == ClusterAccessRequest.cluster_id,
        OrganizationCluster.organization_id == ClusterAccessRequest.organization_id,
        OrganizationCluster.registered_by.is_not(None),
    )
    unrepaired = and_(
        ClusterAccessRequest.state == "failed", ClusterAccessRequest.updated_at <= moment - FAILED_CLOSES_AFTER
    )
    async with session_maker() as db:
        # important: requests before grants, as an answer and a taken role lock them (role_ended.py).
        # The other order deadlocks with either.
        await db.execute(
            select(ClusterAccessRequest.id)
            .where(or_(ClusterAccessRequest.state.in_(OPEN_STATES), ClusterAccessRequest.created_at < moment - KEEP_FINISHED))
            .order_by(ClusterAccessRequest.id)
            .with_for_update()
        )
        # A grant whose cluster was unbound must not come back if the cluster is bound again.
        await db.execute(delete(ClusterViewer).where(~and_(live, bound)))
        # Closed the way a person closes it (requests.decline): the grant it would have raised stays.
        await db.execute(
            update(ClusterAccessRequest)
            .where(unrepaired, still_looking)
            .values(state="approved", level=VIEW, outcome=None, reason=None,
                    round=ClusterAccessRequest.round + 1, next_attempt_at=None, updated_at=moment)
            .execution_options(synchronize_session=False)
        )
        await db.execute(
            update(ClusterAccessRequest)
            .where(or_(
                and_(ClusterAccessRequest.state == "pending", ClusterAccessRequest.expires_at <= moment),
                unrepaired,
                # Whoever approved it no longer has the cluster, so nobody could finish or close it.
                and_(ClusterAccessRequest.state.in_(("delivering", "waiting", "failed")), ~still_held),
            ))
            .values(state="expired", next_attempt_at=None, updated_at=moment)
            .execution_options(synchronize_session=False)
        )
        await db.execute(
            delete(ClusterAccessRequest)
            .where(
                ClusterAccessRequest.state.in_(("approved", "declined", "expired")),
                ClusterAccessRequest.created_at < moment - KEEP_FINISHED,
                # A View Only grant is raised to Full Access through the request it came from.
                or_(ClusterAccessRequest.level.is_(None), ClusterAccessRequest.level != VIEW, ~still_looking),
            )
            .execution_options(synchronize_session=False)
        )
        await db.commit()


_STEPS = (sweep_once, settle_arrivals, member_removals.sweep)
_HOUSEKEEPING = (expire_and_prune, member_removals.prune)


async def _loop(session_maker: Callable[[], Any], interval: float) -> None:
    assert _wake is not None
    # Jittered so workers started together do not claim in lockstep.
    await asyncio.sleep(random.uniform(0, interval))
    ticks = 0
    while True:
        _wake.clear()
        for step in _STEPS + (_HOUSEKEEPING if ticks % HOUSEKEEPING_EVERY_TICKS == 0 else ()):
            try:
                await step(session_maker)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a database blip must not end the loop
                logger.warning("Cluster access sweep failed in %s", step.__name__, exc_info=True)
        ticks += 1
        try:
            await asyncio.wait_for(_wake.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def start_cluster_access_sweeper(session_maker: Callable[[], Any], interval: float = TICK_SECONDS) -> None:
    global _task, _wake
    if _task is None or _task.done():
        _wake = asyncio.Event()
        _task = asyncio.get_running_loop().create_task(_loop(session_maker, interval))


async def stop_cluster_access_sweeper() -> None:
    global _task, _wake
    task, _task, _wake = _task, None, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
