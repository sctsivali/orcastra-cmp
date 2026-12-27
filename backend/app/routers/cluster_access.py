"""Ask for a cluster someone else registered, and answer those who ask.

Asking needs the partner role, as registering does. Who may answer is not a role: it is whoever runs
the organization that registered the cluster, decided per request (services/cluster_access).
"""

import asyncio
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Path, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import AuthenticatedUser, check_read_only_mode, require_partner
from app.models.schemas import CLUSTER_ID_MAX, CLUSTER_ID_PATTERN, cluster_endpoint
from app.routers.cluster_registration import get_cert_manager
from app.services.cluster_access import listing, requests
from app.services.registration_budget import spend_registration_budget

router = APIRouter(prefix="/cluster-access", tags=["Cluster Access"])

RequestId = Annotated[str, Path(min_length=36, max_length=36, pattern=r"^[0-9a-f-]{36}$")]


class AskForAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # What a registration accepts: the id asked for is one a registration was refused for.
    cluster_id: str = Field(..., min_length=1, max_length=CLUSTER_ID_MAX, pattern=CLUSTER_ID_PATTERN)
    endpoint: Optional[Annotated[str, AfterValidator(cluster_endpoint)]] = Field(
        None,
        max_length=2048,
        description="The server a registration was refused for. The request goes to whoever runs it, "
        "and is shown to the requester under the cluster_id they typed",
    )


class ApproveAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["view", "full"] = Field(
        ..., description="view: look at this cluster only. full: partner of the organization that runs it"
    )
    organization_id: Optional[int] = Field(
        None, description="Which organization answers, where several registered the cluster"
    )


@router.post("/requests", response_model=listing.MyRequest, dependencies=[Depends(check_read_only_mode)])
async def ask_for_access(
    body: AskForAccess,
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> listing.MyRequest:
    """Ask for a registered cluster. An open request for it is returned instead of a second one."""
    # The answer says whether an id or a server is registered, so asking is budgeted like registering,
    # and looking at a server spends the same budget as registering it would.
    if body.endpoint:
        spend_registration_budget("register", user)
    else:
        spend_registration_budget("access-request", user, what="asked for clusters {budget} times")
    typed = cluster_id = body.cluster_id.strip()
    if body.endpoint:
        cert_manager = await asyncio.to_thread(get_cert_manager)
        cluster_id = await requests.registered_at(db, user, cert_manager, body.endpoint)
    row = await requests.create(db, user, cluster_id, asked_as=typed if typed != cluster_id else None)
    return listing.describe(row)


@router.get("/mine", response_model=listing.MyClusterAccess)
async def my_cluster_access(
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> listing.MyClusterAccess:
    """Where the caller's own requests stand, and the clusters they may only look at."""
    return await listing.mine(db, user)


@router.get("/to-answer", response_model=listing.AccessToAnswer)
async def cluster_access_to_answer(
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> listing.AccessToAnswer:
    """Requests for the clusters the caller runs, and who may look at them."""
    return await listing.to_answer(db, user)


@router.post("/requests/{request_id}/approve", response_model=listing.AccessToAnswer, dependencies=[Depends(check_read_only_mode)])
async def approve_access(
    request_id: RequestId,
    body: ApproveAccess,
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> listing.AccessToAnswer:
    """Let the requester look at the cluster, or make them a partner of the organization that runs it."""
    await requests.approve(db, user, request_id, body.level, body.organization_id)
    return await listing.to_answer(db, user)


@router.post("/requests/{request_id}/decline", response_model=listing.AccessToAnswer, dependencies=[Depends(check_read_only_mode)])
async def decline_access(
    request_id: RequestId,
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> listing.AccessToAnswer:
    """Decline a request, or close one that OrcaHub did not finish."""
    await requests.decline(db, user, request_id)
    return await listing.to_answer(db, user)


@router.post("/requests/{request_id}/retry", response_model=listing.AccessToAnswer, dependencies=[Depends(check_read_only_mode)])
async def retry_access(
    request_id: RequestId,
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> listing.AccessToAnswer:
    """Send an approval to OrcaHub again."""
    await requests.retry(db, user, request_id)
    return await listing.to_answer(db, user)


@router.delete("/viewers/{viewer_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(check_read_only_mode)])
async def remove_viewer(
    viewer_id: Annotated[int, Path(ge=1)],
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
) -> None:
    """End someone's View Only access to one cluster."""
    await requests.remove_viewer(db, user, viewer_id)
