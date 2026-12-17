"""The caller's own sign-in history (Settings > Account) and the report that adds to it.

Both routes take any caller with a role (require_authenticated): a sign-in is recorded and read
for the caller alone, and nothing here reads or names another account. A caller with no role
reaches only GET /me/access, so its sign-ins start being recorded once it is given one.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser, oauth2_scheme
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.rbac import require_authenticated
from app.services import account_sign_ins as store
from app.services.activity_logger import get_activity_logger

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/me", tags=["Me"])

# The callback reports with the token it was just given. An older token is a replay or a
# refreshed session, neither of which is a new sign-in.
FRESH_TOKEN_SECONDS = 300
# Clock skew allowed between this server and the identity provider.
_SKEW = timedelta(seconds=60)


class SignInRecorded(BaseModel):
    id: str
    recorded: bool


class SignInEntry(BaseModel):
    id: str
    signed_in_at: datetime
    method: Literal["identity_provider", "certificate"]
    # Only when a trusted proxy named the address; otherwise the page says it was not recorded.
    client_ip: Optional[str] = None
    user_agent: Optional[str] = None


class SignInHistory(BaseModel):
    items: List[SignInEntry]
    retention_days: int


# A principal whose token names no issuer (an edition's own sign-in) keeps its history under this.
LOCAL_ISSUER = "local"


def _identity(user: AuthenticatedUser) -> tuple:
    claims = user.raw_claims or {}
    # The issuer the token was verified against (core/auth.validate_jwt checks it).
    issuer = str(claims.get("iss") or LOCAL_ISSUER).strip()
    subject = str(claims.get("sub") or user.user_id or "").strip()
    if not issuer or not subject:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "sign_in_identity_incomplete", "message": "The token names no issuer or subject."},
        )
    return issuer, subject


@router.post("/sign-ins", response_model=SignInRecorded, summary="Record this session's sign-in")
async def report_sign_in(
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(oauth2_scheme),
    user: AuthenticatedUser = Depends(require_authenticated()),
    db: AsyncSession = Depends(get_db),
) -> SignInRecorded:
    # important: no check_read_only_mode. A sign-in is the caller's own audit record, which the
    # audit trail keeps writing in read-only mode too.
    response.headers["Cache-Control"] = "no-store"
    claims = user.raw_claims or {}
    now = datetime.now(timezone.utc)
    issued = store.epoch(claims.get("iat"))
    if issued is None or now - issued > timedelta(seconds=FRESH_TOKEN_SECONDS) or issued - now > _SKEW:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "sign_in_token_not_fresh", "message": "Only a token issued at sign-in can report it."},
        )
    issuer, subject = _identity(user)
    token = credentials.credentials if credentials else ""
    row_id = store.sign_in_id(issuer, subject, store.session_key(claims, token))
    signed_in_at = store.epoch(claims.get("auth_time")) or issued
    if signed_in_at > now:
        signed_in_at = now
    client = store.client_from(
        getattr(request.state, "client_ip", None),
        getattr(request.state, "client_ip_source", None),
        request.headers.get("user-agent"),
    )
    recorded = await store.record(
        db,
        row_id=row_id,
        issuer=issuer,
        subject=subject,
        email=user.email or subject,
        signed_in_at=signed_in_at,
        client=client,
    )
    if recorded:
        _audit_sign_in(user, row_id)
    return SignInRecorded(id=row_id, recorded=recorded)


def _audit_sign_in(user: AuthenticatedUser, row_id: str) -> None:
    try:
        get_activity_logger().log_activity(
            action="auth.login",
            target_type="account",
            target_id=user.email or user.user_id,
            details={"method": "identity_provider", "sign_in_id": row_id},
            actor_user_id=user.email or user.user_id,
            # One audit record per sign-in, even if two workers race the same report.
            event_id=f"auth.login:{row_id}",
        )
    except Exception:  # noqa: BLE001 - the row is the record; a failed audit line must not undo it
        logger.warning("Could not write the audit record for a sign-in", exc_info=True)


@router.get("/sign-ins", response_model=SignInHistory, summary="This account's sign-in history")
async def list_my_sign_ins(
    response: Response,
    limit: int = Query(default=50, ge=1, le=store.MAX_HISTORY),
    user: AuthenticatedUser = Depends(require_authenticated()),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> SignInHistory:
    # Addresses and browsers are personal: never kept by a shared cache.
    response.headers["Cache-Control"] = "no-store, private"
    issuer, subject = _identity(user)
    rows = await store.history(db, issuer=issuer, subject=subject, limit=limit)
    return SignInHistory(
        items=[
            SignInEntry(
                id=row.id,
                signed_in_at=store.aware(row.signed_in_at),
                method=row.method,
                client_ip=row.client_ip,
                user_agent=row.user_agent,
            )
            for row in rows
        ],
        retention_days=int(settings.account_sign_in_retention_days),
    )
