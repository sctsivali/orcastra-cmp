"""End what somebody holds through access requests when an Administrator takes their Partner role.

A View Only grant and an open request follow the address, not the role. Without this both would wait
behind the missing role and open the cluster again the moment it is given back, with nobody deciding.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

from sqlalchemy import and_, delete, func, or_, select

from app.models.cluster_access_models import OPEN_STATES, VIEW, ClusterAccessRequest, ClusterViewer
from app.services.activity_logger import get_activity_logger

activity_logger = get_activity_logger()

REASON = "role_ended"


@dataclass
class Ended:
    requests: List[Tuple[str, str, Optional[int], str]]  # id, cluster, organization, state it was in
    viewers: List[Tuple[str, Optional[int]]]  # cluster, organization


async def hold_requests(db: Any, email: str) -> List[ClusterAccessRequest]:
    """Lock every request of this person that is open or gave View Only.

    important: call it before any organization row or roster is locked. An answer and the deletion of
    an organization take the request first, so the other order would deadlock with them.
    """
    return list((await db.execute(
        select(ClusterAccessRequest)
        .where(
            func.lower(ClusterAccessRequest.requester_email) == email.strip().lower(),
            or_(
                ClusterAccessRequest.state.in_(OPEN_STATES),
                and_(ClusterAccessRequest.state == "approved", ClusterAccessRequest.level == VIEW),
            ),
        )
        .order_by(ClusterAccessRequest.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().all())


async def end_all(db: Any, email: str, requests: List[ClusterAccessRequest], *, late: bool = False) -> Ended:
    """End those requests and all their View Only. The caller commits it with the change of role.

    `late`: found afterwards, so only the View Only these requests gave.

    A request OrcaHub is being asked about ends too: the sweep drops its answer, and somebody OrcaHub
    adds after all comes in through its member list, where an Administrator sees them.
    """
    was = [(row.id, row.cluster_id, row.organization_id, row.state) for row in requests if row.state in OPEN_STATES]
    for row in requests:
        # They can ask again at once: this is not the same answer as being declined.
        row.state, row.reason = "expired", REASON
        row.next_attempt_at = row.locked_by = row.lease_until = None
    given = func.lower(ClusterViewer.user_email) == email.strip().lower()
    if late:
        given = and_(given, ClusterViewer.request_id.in_([row.id for row in requests]))
    viewers = (await db.execute(
        delete(ClusterViewer)
        .where(given)
        .returning(ClusterViewer.cluster_id, ClusterViewer.organization_id)
    )).tuples().all()
    return Ended(requests=was, viewers=sorted(viewers, key=lambda row: row[0]))


def log_ended(email: str, ended: Ended) -> None:
    for cluster_id, organization_id in ended.viewers:
        activity_logger.log_activity(
            action="cluster.access.remove",
            target_type="cluster",
            target_id=cluster_id,
            target_host=cluster_id,
            target_organization_id=organization_id,
            details={"user": email, "level": VIEW, "reason": REASON},
        )
    for request_id, cluster_id, organization_id, was in ended.requests:
        activity_logger.log_activity(
            action="cluster.access.decline",
            target_type="cluster",
            target_id=cluster_id,
            target_host=cluster_id,
            target_organization_id=organization_id,
            details={"request_id": request_id, "requester": email, "was": was, "reason": REASON},
        )
