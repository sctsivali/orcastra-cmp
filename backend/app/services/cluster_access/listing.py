"""What each side of a cluster access request reads.

The requester reads where their request stands, never who answered or why OrcaHub refused: a ban or
an approver's lost role is not theirs to know. The people who run the cluster read the reason, since
they are the ones who can act on it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional, Set

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.auth import AuthenticatedUser
from app.models.cluster_access_models import FULL, OPEN_STATES, VIEW, ClusterAccessRequest, ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import Organization
from app.services.cluster_access.common import ASK_AGAIN_AFTER, SLOW_AFTER, aware, now
from app.services.cluster_access.holders import Holder, answerable, full_access_blocked, runs
from app.services.cluster_access.requests import can_retry

State = Literal["pending", "delivering", "waiting", "failed", "approved", "declined", "expired"]
Level = Literal["view", "full"]
# How long a settled request still shows to the person who asked.
SHOW_SETTLED_FOR = timedelta(days=14)


class MyRequest(BaseModel):
    id: str
    cluster_id: str = Field(..., description="The id the requester typed, until they reach the cluster")
    asked_as: Optional[str] = Field(None, description="The id they typed, when the server is registered under another")
    state: State
    level: Optional[Level] = None
    # Read out to the approver, so it is only sent while there is something to approve.
    match_code: Optional[str] = None
    organization_name: Optional[str] = Field(None, description="Named once they are a member of it")
    next_step: Optional[Literal["accept_invitation", "create_account"]] = None
    created_at: datetime
    expires_at: datetime
    can_ask_again_at: Optional[datetime] = None


class MyClusterAccess(BaseModel):
    requests: List[MyRequest]
    view_only_clusters: List[str]


class HolderOption(BaseModel):
    id: Optional[int] = None
    name: Optional[str] = None
    synced: bool = False
    full_access_blocked: Optional[Literal["no_organization", "needs_partner"]] = None


class RequestToAnswer(BaseModel):
    id: str
    cluster_id: str
    requester_email: str
    match_code: str
    state: State
    level: Optional[Level] = None
    created_at: datetime
    expires_at: datetime
    organizations: List[HolderOption]
    has_view_only: bool = False
    reason: Optional[str] = None
    outcome: Optional[str] = None
    roster_push: Optional[str] = None
    invitation_expires_at: Optional[datetime] = None
    slow: bool = False
    can_retry: bool = False


class Viewer(BaseModel):
    id: int
    cluster_id: str
    user_email: str
    granted_by: str
    created_at: datetime
    organization: HolderOption
    # The request that Full Access is given through; None when it is gone.
    request_id: Optional[str] = None


class AccessToAnswer(BaseModel):
    requests: List[RequestToAnswer]
    viewers: List[Viewer]


def describe(
    row: ClusterAccessRequest, organization_name: Optional[str] = None, *, reached: bool = False
) -> MyRequest:
    """The request as the person who sent it reads it. `reached`: they already see the cluster."""
    declined = aware(row.decided_at) if row.state == "declined" else None
    step = None
    if row.state == "waiting" and row.outcome == "invited":
        step = "accept_invitation"
    elif row.state == "failed" and row.reason == "requester_no_account":
        step = "create_account"
    return MyRequest(
        id=row.id,
        cluster_id=row.cluster_id if reached or not row.asked_as else row.asked_as,
        asked_as=row.asked_as,
        state=row.state,
        level=row.level,
        match_code=row.match_code if row.state == "pending" else None,
        organization_name=organization_name if row.state == "approved" and row.level == FULL else None,
        next_step=step,
        created_at=aware(row.created_at),
        expires_at=aware(row.expires_at),
        can_ask_again_at=declined + ASK_AGAIN_AFTER if declined else None,
    )


async def mine(db: Any, user: AuthenticatedUser) -> MyClusterAccess:
    """The caller's newest request per cluster, and the clusters they may only look at."""
    from app.core.org_scope import get_user_allowed_clusters
    from app.core.view_only import viewer_projects

    moment = now()
    rows = (await db.execute(
        select(ClusterAccessRequest, Organization.name, ClusterRegistration.registration_id)
        .outerjoin(Organization, Organization.id == ClusterAccessRequest.organization_id)
        .outerjoin(
            ClusterRegistration,
            (ClusterRegistration.cluster_id == ClusterAccessRequest.cluster_id)
            & ClusterRegistration.ended_at.is_(None),
        )
        .where(func.lower(ClusterAccessRequest.requester_email) == (user.email or "").lower())
        .order_by(ClusterAccessRequest.created_at.desc())
    )).all()
    allowed = await get_user_allowed_clusters(user, db)
    viewed = [] if allowed is None else sorted(await viewer_projects(db, user.email or "", besides=allowed))

    def over(row: ClusterAccessRequest, registration_id: Optional[str]) -> bool:
        if row.state == "approved":
            # Access given and taken away since. The page must not go on saying they have it.
            still = allowed is None or row.cluster_id in allowed or (row.level == VIEW and row.cluster_id in viewed)
            return not still
        if row.state == "pending" and (aware(row.expires_at) or moment) <= moment:
            return True
        return row.state in OPEN_STATES and registration_id != row.registration_id

    newest: Dict[str, MyRequest] = {}
    for row, organization_name, registration_id in rows:
        if row.cluster_id in newest:
            continue
        reached = allowed is None or row.cluster_id in allowed or row.cluster_id in viewed
        item = describe(row, organization_name, reached=reached)
        if over(row, registration_id):
            item = item.model_copy(update={"state": "expired", "match_code": None, "organization_name": None})
        settled_at = aware(row.updated_at) or item.created_at
        if item.state in OPEN_STATES or settled_at + SHOW_SETTLED_FOR > moment:
            newest[row.cluster_id] = item
    return MyClusterAccess(requests=list(newest.values()), view_only_clusters=viewed)


def _option(holder: Holder, own: Set[int]) -> HolderOption:
    return HolderOption(
        id=holder.organization_id,
        name=holder.organization_name,
        synced=holder.synced,
        full_access_blocked=full_access_blocked(holder, own),
    )


async def to_answer(db: Any, user: AuthenticatedUser) -> AccessToAnswer:
    """Every request the caller can act on, oldest first, and everyone they let look."""
    mine = await answerable(db, user)
    # The usual answer is an empty list, so ask that before reading who may do what.
    if not mine or not await _anything_to_show(db, sorted(mine)):
        return AccessToAnswer(requests=[], viewers=[])
    moment = now()
    own = await runs(db, user)
    options = {
        cluster: [(holder, _option(holder, own)) for holder in holders] for cluster, holders in mine.items()
    }
    live = ClusterRegistration.ended_at.is_(None)
    viewers = (await db.execute(
        select(ClusterViewer)
        .join(ClusterRegistration, (ClusterRegistration.cluster_id == ClusterViewer.cluster_id)
              & (ClusterRegistration.registration_id == ClusterViewer.registration_id) & live)
        .where(ClusterViewer.cluster_id.in_(sorted(options)))
        .order_by(ClusterViewer.cluster_id, ClusterViewer.user_email)
    )).scalars().all()
    looking = {(v.cluster_id, v.user_email.lower()) for v in viewers}
    rows = (await db.execute(
        select(ClusterAccessRequest)
        .join(ClusterRegistration, (ClusterRegistration.cluster_id == ClusterAccessRequest.cluster_id)
              & (ClusterRegistration.registration_id == ClusterAccessRequest.registration_id) & live)
        .where(ClusterAccessRequest.cluster_id.in_(sorted(options)), ClusterAccessRequest.state.in_(OPEN_STATES))
        .order_by(ClusterAccessRequest.created_at)
    )).scalars().all()

    requests: List[RequestToAnswer] = []
    for row in rows:
        held = [
            option for holder, option in options[row.cluster_id]
            if row.level is None or holder.organization_id == row.organization_id
        ]
        if not held or (row.state == "pending" and (aware(row.expires_at) or moment) <= moment):
            continue
        delivered = aware(row.delivered_at)
        requests.append(RequestToAnswer(
            id=row.id,
            cluster_id=row.cluster_id,
            requester_email=row.requester_email,
            match_code=row.match_code,
            state=row.state,
            level=row.level,
            created_at=aware(row.created_at),
            expires_at=aware(row.expires_at),
            organizations=held,
            has_view_only=(row.cluster_id, row.requester_email.lower()) in looking,
            reason=row.reason,
            outcome=row.outcome,
            roster_push=row.roster_push,
            invitation_expires_at=aware(row.invitation_expires_at),
            slow=row.state == "waiting" and row.outcome != "invited"
            and delivered is not None and delivered + SLOW_AFTER <= moment,
            can_retry=can_retry(row, moment) and not any(o.full_access_blocked for o in held),
        ))
    being_raised = {r.id for r in requests if r.level is not None}
    # Someone who asked again is answered on that request, which offers Full Access too.
    asked_again = {
        (row.cluster_id, row.requester_email.lower()) for row in rows
        if row.state != "pending" or (aware(row.expires_at) or moment) > moment
    }
    raisable = set((await db.execute(
        select(ClusterAccessRequest.id).where(
            ClusterAccessRequest.id.in_([v.request_id for v in viewers if v.request_id]),
            ClusterAccessRequest.state == "approved",
            ClusterAccessRequest.level == VIEW,
        )
    )).scalars().all())
    shown: List[Viewer] = []
    for viewer in viewers:
        option = next(
            (o for h, o in options[viewer.cluster_id] if h.organization_id == viewer.organization_id), None
        )
        if option is None or viewer.request_id in being_raised:
            continue
        shown.append(Viewer(
            id=viewer.id,
            cluster_id=viewer.cluster_id,
            user_email=viewer.user_email,
            granted_by=viewer.granted_by,
            created_at=aware(viewer.created_at),
            organization=option,
            request_id=viewer.request_id if viewer.request_id in raisable
            and (viewer.cluster_id, viewer.user_email.lower()) not in asked_again else None,
        ))
    return AccessToAnswer(requests=requests, viewers=shown)


async def _anything_to_show(db: Any, clusters: List[str]) -> bool:
    if await db.scalar(select(ClusterViewer.id).where(ClusterViewer.cluster_id.in_(clusters)).limit(1)):
        return True
    return await db.scalar(
        select(ClusterAccessRequest.id)
        .where(ClusterAccessRequest.cluster_id.in_(clusters), ClusterAccessRequest.state.in_(OPEN_STATES))
        .limit(1)
    ) is not None
