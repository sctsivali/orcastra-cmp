"""Every change a person makes to a cluster access request: ask, approve, decline, retry, remove.

Callers pass the signed-in user; the right to answer is decided here, again on every call, from the
database (holders.answerable). Someone who may not answer gets the same 404 as for a request that does
not exist.
"""

from __future__ import annotations

import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, AsyncIterator, List, NoReturn, Optional

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core.auth import AuthenticatedUser
from app.models.cluster_access_models import (
    FULL, OPEN_STATES, VIEW, ClusterAccessRequest, ClusterViewer,
)
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.services import member_removals, same_server
from app.services.activity_logger import get_activity_logger
from app.services.cluster_access import sweeper
from app.services.cluster_access.common import (
    ASK_AGAIN_AFTER, SLOW_AFTER, aware, end_view_of_the_account_that_asked, identity_changed, member_role, now, refuse,
    viewer_of,
)
from app.services.cluster_access.holders import (
    Holder, answerable, full_access_blocked, holders_of, is_admin, runs,
)
from app.services.cluster_generations import active_registration
from app.services.cluster_parties import RUNNING_ROLES, orgs_run_on
from app.services.integration_key_ownership import _dialect_name
from app.services.migration_fence import MigrationFenceConflict, guard_organization_mutation

activity_logger = get_activity_logger()

VALID_FOR = timedelta(days=14)
MAX_PER_DAY = 5
# No 0/O, 1/I/L, 2/Z, 5/S or 8/B: two people compare the code by voice.
_CODE_LETTERS = "ACDEFGHJKMNPQRTUVWXY"
_CODE_DIGITS = "34679"


def _match_code() -> str:
    def pair() -> str:
        return secrets.choice(_CODE_LETTERS) + secrets.choice(_CODE_DIGITS)

    return f"{pair()} {pair()}"


def _audit(action: str, row: ClusterAccessRequest, **details: Any) -> None:
    activity_logger.log_activity(
        action=action,
        target_type="cluster",
        target_id=row.cluster_id,
        target_host=row.cluster_id,
        target_organization_id=row.organization_id,
        details={"request_id": row.id, "requester": row.requester_email, **details},
    )


# ── asking ─────────────────────────────────────────────────────────────────────────────────────

async def _open_request(
    db: Any, cluster_id: str, email: str, registration_id: str, holders: List[Holder]
) -> Optional[ClusterAccessRequest]:
    """This person's open request for the cluster. One that nobody can answer any more is ended here."""
    row = await db.scalar(
        select(ClusterAccessRequest).where(
            ClusterAccessRequest.cluster_id == cluster_id,
            func.lower(ClusterAccessRequest.requester_email) == email.lower(),
            ClusterAccessRequest.state.in_(OPEN_STATES),
        )
    )
    if row is None:
        return None
    expired = row.state == "pending" and (aware(row.expires_at) or now()) <= now()
    # Approved by an organization that has lost the cluster since, or that is gone.
    abandoned = row.level is not None and (
        row.organization_id is None or row.organization_id not in {h.organization_id for h in holders}
    )
    if not expired and not abandoned and row.registration_id == registration_id:
        return row
    row.state, row.next_attempt_at = "expired", None
    # Flushed, not committed: a commit here would let this person's next request past the lock.
    await db.flush()
    return None


async def _refuse_someone_already_inside(db: Any, user: AuthenticatedUser, holders: List[Holder]) -> None:
    own = await runs(db, user)
    for holder in holders:
        if holder.registrant == user.email or holder.organization_id in own:
            refuse(409, "already_has_access", "You already run this cluster. Open it from your Clusters list.")
    for holder in holders:
        if holder.organization_id is not None and await member_role(db, holder.organization_id, user.email):
            refuse(
                409, "already_member",
                f"You are already in {holder.organization_name}, which runs this cluster, with a role that "
                f"cannot register it. Ask a partner of {holder.organization_name} to change your role.",
            )


async def _one_ask_at_a_time(db: Any, email: str) -> None:
    """Hold this person's other requests until this transaction ends, so the daily count is exact."""
    if _dialect_name(db) == "postgresql":
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"cluster-access:{email.lower()}", 0))))


async def _refuse_too_soon(db: Any, cluster_id: str, email: str) -> None:
    moment = now()
    declined = aware(await db.scalar(
        select(func.max(ClusterAccessRequest.decided_at)).where(
            ClusterAccessRequest.cluster_id == cluster_id,
            func.lower(ClusterAccessRequest.requester_email) == email.lower(),
            ClusterAccessRequest.state == "declined",
        )
    ))
    if declined is not None and declined + ASK_AGAIN_AFTER > moment:
        refuse(
            409, "declined_recently",
            "Your last request for this cluster was declined. You can ask again 24 hours after that.",
            retry_at=(declined + ASK_AGAIN_AFTER).isoformat(),
        )
    recent = (await db.execute(
        select(ClusterAccessRequest.created_at).where(
            func.lower(ClusterAccessRequest.requester_email) == email.lower(),
            ClusterAccessRequest.created_at > moment - timedelta(days=1),
        ).order_by(ClusterAccessRequest.created_at)
    )).scalars().all()
    if len(recent) >= MAX_PER_DAY:
        first = aware(recent[-MAX_PER_DAY]) or moment
        refuse(
            429, "too_many_requests",
            f"You have sent {MAX_PER_DAY} access requests in the last 24 hours. Try again later.",
            retry_at=(first + timedelta(days=1)).isoformat(),
        )


async def registered_at(db: Any, user: AuthenticatedUser, cert_manager: Any, endpoint: str) -> str:
    """The cluster the server at `endpoint` is registered as, one somebody runs if there are several."""
    names = await same_server.registered_as(cert_manager, endpoint, user)
    if not names:
        refuse(404, "cluster_not_registered", "The server at this endpoint is not registered. You can register it yourself.")
    held = await holders_of(db, names)
    return next((name for name in names if held.get(name)), names[0])


async def create(
    db: Any, user: AuthenticatedUser, cluster_id: str, *, asked_as: Optional[str] = None
) -> ClusterAccessRequest:
    """Ask the people who run `cluster_id`. A request still open for it is returned instead.

    `asked_as` is the id the caller typed when it is not this one. important: they were not told
    which cluster it is, so nothing refused here may name it.
    """
    if is_admin(user):
        refuse(409, "already_has_access", "You are an Administrator, so you already reach every cluster.")
    registration = await active_registration(db, cluster_id)
    bound = await db.scalar(
        select(OrganizationCluster.id).where(OrganizationCluster.cluster_id == cluster_id).limit(1)
    )
    if (registration is None or bound is None) and not asked_as:
        refuse(404, "cluster_not_registered", "No cluster is registered under this ID. You can register it yourself.")
    holders = (await holders_of(db, [cluster_id])).get(cluster_id)
    if registration is None or not holders:
        refuse(
            409, "cluster_has_no_runner",
            "Nobody who could answer runs this cluster. Ask an Administrator for access.",
        )
    registration_id = registration.registration_id
    await _refuse_someone_already_inside(db, user, holders)

    await _one_ask_at_a_time(db, user.email)
    existing = await _open_request(db, cluster_id, user.email, registration_id, holders)
    if existing is not None:
        if existing.asked_as != asked_as:
            # The page offering the request goes by the id typed there.
            existing.asked_as = asked_as
            await db.commit()
        return existing
    await _refuse_too_soon(db, cluster_id, user.email)

    claims = user.raw_claims or {}
    row = ClusterAccessRequest(
        id=str(uuid.uuid4()),
        cluster_id=cluster_id,
        registration_id=registration_id,
        asked_as=asked_as,
        requester_email=user.email,
        requester_issuer=str(claims.get("iss") or "") or None,
        requester_subject=str(claims.get("sub") or user.user_id or "") or None,
        match_code=_match_code(),
        state="pending",
        round=1,
        attempts=0,
        expires_at=now() + VALID_FOR,
        created_at=now(),
        updated_at=now(),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        # Two clicks raced; the other one's row is the request.
        await db.rollback()
        existing = await _open_request(db, cluster_id, user.email, registration_id, holders)
        if existing is None:
            raise
        return existing
    _audit("cluster.access.request", row, **({"asked_as": asked_as} if asked_as else {}))
    return row


# ── answering ──────────────────────────────────────────────────────────────────────────────────

async def _locked(db: Any, request_id: str) -> Optional[ClusterAccessRequest]:
    """The row as committed now, held until this transaction ends, so two answers cannot both land."""
    return (await db.execute(
        select(ClusterAccessRequest)
        .where(ClusterAccessRequest.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def _for_answer(db: Any, user: AuthenticatedUser, request_id: str) -> tuple[ClusterAccessRequest, List[Holder]]:
    """The locked request and the holders this user may answer it for, or 404."""
    row = await _locked(db, request_id)
    mine: List[Holder] = []
    if row is not None:
        mine = (await answerable(db, user, [row.cluster_id])).get(row.cluster_id, [])
        if row.level is not None and not is_admin(user):
            # Settled by one holder: the others have no part in it any more.
            mine = [h for h in mine if h.organization_id == row.organization_id]
    if row is None or not mine:
        refuse(404, "request_not_found", "This request does not exist, or it is not yours to answer.")
    return row, mine


def _refuse_a_deleted_organization() -> NoReturn:
    refuse(409, "cluster_changed", "The organization was deleted at the same moment. Refresh the list.")


async def _commit_answer(db: Any, code: str, message: str) -> None:
    """Commit what was given, or 409 `code` when somebody gave the same at that moment."""
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "foreign key" in str(exc.orig).lower():
            _refuse_a_deleted_organization()
        refuse(409, code, message)


async def _end(db: Any, row: ClusterAccessRequest, state: str, reason: Optional[str] = None) -> None:
    row.state, row.reason = state, reason
    row.next_attempt_at = row.locked_by = row.lease_until = None
    await db.commit()


async def _refuse_a_stale_request(db: Any, row: ClusterAccessRequest) -> None:
    if row.state == "pending" and (aware(row.expires_at) or now()) <= now():
        await _end(db, row, "expired")
        refuse(409, "request_expired", "This request expired before it was answered. They can ask again.")
    registration = await active_registration(db, row.cluster_id)
    if registration is None or registration.registration_id != row.registration_id:
        await _end(db, row, "expired", "cluster_changed")
        refuse(409, "cluster_changed", "This cluster was registered again after the request. They can ask again.")
    if await identity_changed(db, row):
        looked = await end_view_of_the_account_that_asked(db, row)
        await _end(db, row, "expired", "identity_changed")
        refuse(
            409, "identity_changed",
            "This email address now belongs to another account than the one that asked, so "
            + ("its View Only access has ended." if looked else "nothing was given."),
        )


_ASKED_AGAIN = "They have asked again since. Answer that request instead. Refresh the list to see it."


def _chosen(mine: List[Holder], organization_id: Optional[int], decided: Optional[int]) -> Holder:
    wanted = decided if organization_id is None else organization_id
    if wanted is not None:
        mine = [h for h in mine if h.organization_id == wanted]
    if len(mine) != 1:
        refuse(409, "choose_organization", "Several organizations run this cluster. Choose the one to answer for.")
    return mine[0]


@asynccontextmanager
async def _roster_write(db: Any, organization_id: int) -> AsyncIterator[None]:
    try:
        async with guard_organization_mutation(db, organization_id=organization_id):
            yield
    except MigrationFenceConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc


async def approve(
    db: Any, user: AuthenticatedUser, request_id: str, level: str, organization_id: Optional[int] = None
) -> ClusterAccessRequest:
    """Let the requester in. View Only can be raised to Full Access later through the same request."""
    row, mine = await _for_answer(db, user, request_id)
    upgrade = row.state == "approved" and row.level == VIEW and level == FULL
    if row.state != "pending" and not upgrade:
        refuse(409, "already_answered", "This request has already been answered. Refresh the list.")
    await _refuse_a_stale_request(db, row)
    if upgrade:
        holders = (await holders_of(db, [row.cluster_id])).get(row.cluster_id, [])
        if await _open_request(db, row.cluster_id, row.requester_email, row.registration_id, holders):
            refuse(409, "asked_again", _ASKED_AGAIN)
    holder = _chosen(mine, organization_id, row.organization_id if upgrade else None)
    if level == VIEW:
        await _give_view(db, user, row, holder)
    else:
        blocked = full_access_blocked(holder, await runs(db, user))
        if blocked == "no_organization":
            refuse(
                409, blocked,
                "This cluster belongs to a person, not to an organization, so there is nothing to join. "
                "Give View Only, or move the cluster into an organization first.",
            )
        if blocked:
            refuse(
                403, blocked,
                f"OrcaHub manages {holder.organization_name}, so only one of its partners can give Full Access.",
            )
        await _give_full(db, user, row, holder)
    _audit("cluster.access.approve", row, level=level, waits_for_orcahub=row.state == "delivering")
    return row


def _decide(row: ClusterAccessRequest, user: AuthenticatedUser, holder: Holder, level: str) -> None:
    row.level, row.organization_id = level, holder.organization_id
    row.decided_by, row.decided_at = user.email, now()
    row.outcome = row.reason = row.roster_push = None


async def _give_view(db: Any, user: AuthenticatedUser, row: ClusterAccessRequest, holder: Holder) -> None:
    from app.core.org_scope import _query_owned_clusters

    if row.cluster_id in await _query_owned_clusters(row.requester_email, db):
        refuse(
            409, "already_reaches",
            "They already reach this cluster another way, so View Only would add nothing.",
        )
    existing = await viewer_of(db, row.cluster_id, row.requester_email)
    if existing is not None:
        await db.delete(existing)
        await db.flush()
    db.add(ClusterViewer(
        cluster_id=row.cluster_id,
        registration_id=row.registration_id,
        user_email=row.requester_email,
        organization_id=holder.organization_id,
        registrant=holder.registrant if holder.organization_id is None else None,
        granted_by=user.email,
        request_id=row.id,
        created_at=now(),
    ))
    _decide(row, user, holder, VIEW)
    row.state = "approved"
    await _commit_answer(db, "already_answered", "This request has already been answered. Refresh the list.")


async def _give_full(db: Any, user: AuthenticatedUser, row: ClusterAccessRequest, holder: Holder) -> None:
    organization_id = holder.organization_id
    assert organization_id is not None
    role = await member_role(db, organization_id, row.requester_email)
    if role is not None and role not in RUNNING_ROLES:
        refuse(
            409, "already_member",
            f"They are already in {holder.organization_name} with a lower role. A request never changes a role: "
            "change it where the members are managed.",
        )
    if holder.synced:
        organization = await db.get(Organization, organization_id)
        if organization is None:
            _refuse_a_deleted_organization()
        if not organization.external_id or not organization.api_key_id:
            refuse(
                409, "not_connected",
                f"{holder.organization_name} is no longer connected to OrcaHub, so nobody can be added to it.",
            )
        await member_removals.hold_rosters(db, [organization_id])
        await member_removals.cancel(db, organization_id, row.requester_email)
        _decide(row, user, holder, FULL)
        await _send(db, row)
        return

    # The fence takes its own locks and reads the bindings; the request is locked and judged again
    # inside it, so an answer or a removal that landed in between is seen.
    # important: let go of the request first. A deletion of the organization takes the fence and then
    # its requests, so holding one while waiting for the other would deadlock.
    await db.commit()
    async with _roster_write(db, organization_id):
        locked, mine = await _for_answer(db, user, row.id)
        if organization_id not in {h.organization_id for h in mine}:
            refuse(404, "request_not_found", "This request does not exist, or it is not yours to answer.")
        if locked.state not in ("pending", "approved") or locked.level == FULL:
            refuse(409, "already_answered", "This request has already been answered. Refresh the list.")
        if role is None:
            db.add(OrganizationMember(
                organization_id=organization_id, user_email=locked.requester_email, role="partner",
                invited_by=user.email,
            ))
        await finish_full(db, locked, decided=(user, holder))


async def _send(db: Any, row: ClusterAccessRequest) -> None:
    row.state, row.attempts, row.next_attempt_at = "delivering", 0, now()
    row.delivered_at = row.invitation_expires_at = row.locked_by = row.lease_until = None
    # View Only may be raised at the moment the same person asks again.
    await _commit_answer(db, "asked_again", _ASKED_AGAIN)
    sweeper.kick()


async def finish_full(
    db: Any, row: ClusterAccessRequest, *, decided: Optional[tuple[AuthenticatedUser, Holder]] = None
) -> None:
    """The requester runs the organization now: settle the request and end the View Only grant."""
    if decided is not None:
        _decide(row, decided[0], decided[1], FULL)
    viewer = await viewer_of(db, row.cluster_id, row.requester_email)
    if viewer is not None:
        await db.delete(viewer)
    row.state, row.reason = "approved", None
    row.next_attempt_at = row.locked_by = row.lease_until = None
    await _commit_answer(
        db, "already_member", "They were added to the organization at the same moment. Refresh the list.",
    )


async def decline(db: Any, user: AuthenticatedUser, request_id: str) -> ClusterAccessRequest:
    """Say no to a pending request, or close one OrcaHub never finished.

    Closing does not take back what OrcaHub already did, and leaves a View Only grant in place.
    """
    row, _mine = await _for_answer(db, user, request_id)
    if row.state not in OPEN_STATES:
        refuse(409, "already_answered", "This request has already been answered. Refresh the list.")
    if row.state == "delivering" and row.lease_until is not None and aware(row.lease_until) > now():
        # OrcaHub may add them while this is closed, and nobody would learn that it did.
        refuse(409, "being_sent", "OrcaHub is being asked to add them right now. Try again in a moment.")
    was = row.state
    viewer = await viewer_of(db, row.cluster_id, row.requester_email) if was != "pending" else None
    row.decided_by, row.decided_at = user.email, now()
    if viewer is not None and viewer.request_id == row.id:
        # OrcaHub may hold an answer for this round; a later Full Access must be a new event.
        row.level, row.outcome, row.round = VIEW, None, row.round + 1
        await _end(db, row, "approved")
    else:
        await _end(db, row, "declined")
    _audit("cluster.access.decline", row, was=was)
    return row


def starts_a_new_round(row: ClusterAccessRequest) -> bool:
    """Whether OrcaHub stored an answer that the same event would only repeat."""
    if row.reason == "removed":
        return True
    if row.outcome == "refused":
        return row.reason != "organization_mismatch"
    return row.outcome == "invited" or (row.outcome == "already_member" and row.reason == "lower_role")


def can_retry(row: ClusterAccessRequest, moment: Optional[datetime] = None) -> bool:
    if row.state == "failed":
        return row.reason != "identity_changed"
    if row.state != "waiting":
        return False
    delivered = aware(row.delivered_at)
    return row.outcome == "invited" or delivered is None or delivered + SLOW_AFTER <= (moment or now())


async def retry(db: Any, user: AuthenticatedUser, request_id: str) -> ClusterAccessRequest:
    """Send the approval to OrcaHub again. Whoever presses it becomes the approver OrcaHub checks."""
    row, mine = await _for_answer(db, user, request_id)
    if not can_retry(row):
        if row.state == "waiting":
            refuse(409, "still_waiting", "OrcaHub has confirmed this. The new member can take up to an hour to arrive.")
        if row.reason == "identity_changed":
            refuse(409, "identity_changed", "This email address now belongs to another account than the one that asked. Close the request.")
        refuse(409, "nothing_to_retry", "There is nothing to send again. Refresh the list.")
    await _refuse_a_stale_request(db, row)
    holder = _chosen(mine, None, row.organization_id)
    if full_access_blocked(holder, await runs(db, user)):
        refuse(
            403, "needs_partner",
            f"OrcaHub manages {holder.organization_name}, so only one of its partners can give Full Access.",
        )
    await member_removals.hold_rosters(db, [holder.organization_id])
    await member_removals.cancel(db, holder.organization_id, row.requester_email)
    new_round = starts_a_new_round(row)
    row.round += 1 if new_round else 0
    _decide(row, user, holder, FULL)
    await _send(db, row)
    _audit("cluster.access.retry", row, round=row.round)
    return row


# ── View Only grants ───────────────────────────────────────────────────────────────────────────

async def may_manage_viewer(db: Any, user: AuthenticatedUser, viewer: ClusterViewer) -> bool:
    if is_admin(user):
        return True
    if viewer.organization_id is None:
        return viewer.registrant == user.email
    return viewer.organization_id in (await orgs_run_on(db, user.email or "", {viewer.cluster_id}))[viewer.cluster_id]


async def remove_viewer(db: Any, user: AuthenticatedUser, viewer_id: int) -> None:
    """End a View Only grant. It stops at the person's next request."""
    viewer = await db.get(ClusterViewer, viewer_id)
    if viewer is None or not await may_manage_viewer(db, user, viewer):
        refuse(404, "viewer_not_found", "This access does not exist any more, or it is not yours to remove.")
    row = await _locked(db, viewer.request_id) if viewer.request_id else None
    if row is not None and row.level == VIEW:
        # They can ask again at once: being removed is not the same answer as being declined.
        row.state, row.reason = "expired", "removed"
    cluster_id, email, organization_id = viewer.cluster_id, viewer.user_email, viewer.organization_id
    # Read again under the lock: a second click, or another partner, may have ended it already.
    ended = await db.execute(delete(ClusterViewer).where(ClusterViewer.id == viewer_id).returning(ClusterViewer.id))
    if ended.scalar_one_or_none() is None:
        await db.rollback()
        refuse(404, "viewer_not_found", "This access does not exist any more, or it is not yours to remove.")
    await db.commit()
    activity_logger.log_activity(
        action="cluster.access.remove",
        target_type="cluster",
        target_id=cluster_id,
        target_host=cluster_id,
        target_organization_id=organization_id,
        details={"user": email, "level": VIEW},
    )
