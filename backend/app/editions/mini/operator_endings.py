"""End what an operator could do without signing in, when it is revoked, deleted or given a lower role.

An API key acts for whoever made it, a cluster certificate opens the cluster itself, and an open access
request or a View Only follows the address. None of them needs the sign-in certificate, so refusing
that certificate stops none of them. What the new role could still make stays (services/maker_rights.py),
and nothing that ended comes back when the operator is reactivated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, List, Optional

from sqlalchemy import func, select

from app.core.rbac import ROLE_HIERARCHY, Role
from app.editions.mini import identities
from app.models.mini_identity_models import AuditLogEntry, LocalIdentity
from app.services import ended_access
from app.services.cluster_access import role_ended


async def lowest_role_since(email: str, since: datetime) -> Optional[Role]:
    """The lowest role this operator had at any moment since then, from the audit log; None when it never
    went down. Revoked and deleted count as Tenant: neither could make anything."""
    # Another worker may accept a session for this much longer.
    since -= timedelta(seconds=identities.MEMO_SECONDS)
    async with identities.async_session_maker() as db:
        rows = (await db.execute(
            select(AuditLogEntry.action, AuditLogEntry.details)
            .join(LocalIdentity, LocalIdentity.uuid == AuditLogEntry.target_id)
            .where(func.lower(LocalIdentity.email) == email.lower(), AuditLogEntry.occurred_at >= since,
                   AuditLogEntry.action.in_(("identity.update", "identity.revoke", "identity.delete")))
        )).all()
    roles = [Role.TENANT if action != "identity.update" else Role(details["role"]) for action, details in rows
             if action != "identity.update" or (details or {}).get("role")]
    return min(roles, key=ROLE_HIERARCHY.__getitem__, default=None)


@dataclass
class Ending:
    """One operator losing access. `hold`, change the operator, `record`, commit, `announce`."""

    email: str
    by: str
    # None while the operator stays a Partner or an Administrator, who may keep asking for clusters.
    requests: Optional[List[Any]] = None
    ended: Optional[role_ended.Ended] = None

    @classmethod
    async def hold(cls, db: Any, email: str, *, by: str, role: Optional[str]) -> "Ending":
        """`role`: the one the operator has afterwards, None when it cannot sign in at all."""
        asked = None if role in ("admin", "partner") else await role_ended.hold_requests(db, email)
        return cls(email=email, by=by, requests=asked)

    async def record(self, db: Any) -> None:
        if self.requests is not None:
            self.ended = await role_ended.end_all(db, self.email, self.requests)
        await ended_access.record_everything(db, self.email, by=self.by)

    def announce(self) -> None:
        if self.ended is not None:
            role_ended.log_ended(self.email, self.ended)
        ended_access.kick(self.email)
