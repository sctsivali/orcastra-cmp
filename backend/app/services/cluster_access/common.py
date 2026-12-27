"""What every part of a cluster access request shares: time, refusals and the identity check."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, NoReturn, Optional

from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.db_models import IdentityBinding, OrganizationMember

ASK_AGAIN_AFTER = timedelta(hours=24)
# How long a member row may take before the approver can send the event again.
SLOW_AFTER = timedelta(minutes=60)


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: Optional[datetime]) -> Optional[datetime]:
    # SQLite hands timestamps back without a zone; every one stored here is UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def refuse(status: int, code: str, message: str, **extra: Any) -> NoReturn:
    raise HTTPException(status_code=status, detail={"error": code, "message": message, **extra})


async def identity_changed(db: Any, row: ClusterAccessRequest) -> bool:
    """Whether the requester's address stopped belonging to the account that asked.

    Access is keyed by address, so answering would let another account in. An Administrator resets a
    binding when an address changes hands, so one that is gone counts as changed: nobody has signed in
    with the address since.
    """
    if not row.requester_issuer or not row.requester_subject:
        return False
    bound = await db.scalar(
        select(IdentityBinding.subject).where(
            IdentityBinding.issuer == row.requester_issuer,
            IdentityBinding.email == row.requester_email.strip().lower(),
        )
    )
    if bound is None:
        return get_settings().identity_binding_enabled
    return bound != row.requester_subject


async def member_role(db: Any, organization_id: int, email: str) -> Optional[str]:
    """The role of the row this exact address holds, the way every access check matches it."""
    return await db.scalar(
        select(OrganizationMember.role).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_email == email,
        )
    )


async def viewer_of(db: Any, cluster_id: str, email: str) -> Optional[ClusterViewer]:
    return await db.scalar(
        select(ClusterViewer).where(
            ClusterViewer.cluster_id == cluster_id,
            func.lower(ClusterViewer.user_email) == email.strip().lower(),
        )
    )


async def end_view_of_the_account_that_asked(db: Any, row: ClusterAccessRequest) -> bool:
    """End View Only given for this request or before it. The caller commits.

    For an address that now belongs to another account: whatever it held when this request was made
    was given to the one that asked. A grant given since, on another request, is the new account's own.
    """
    viewer = await viewer_of(db, row.cluster_id, row.requester_email)
    if viewer is None or (viewer.request_id != row.id and aware(viewer.created_at) > aware(row.created_at)):
        return False
    await db.delete(viewer)
    return True
