"""The console page a customer reaches from an integration's link: no dashboard login.

POST /console-launch/redeem spends the one-time token from the link and opens a console session;
POST /console-launch/tickets turns that session into socket tickets for its one instance and kind,
as often as the page connects. The sockets are in routers/console_link_sockets.py. The flow is in core/console_launch.py.

important: the only credentials here are the two random tokens, sent in a JSON body (never a
cookie, so there is no cross-site request to forge, and never a URL). Every answer is no-store.
Refusals carry a code and a sentence written for the customer, not the key's internals: a customer
learns that the console is no longer available, not which grant changed.
"""

import logging
from dataclasses import replace
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.core import console_launch
from app.core.dependencies import check_read_only_mode
from app.core.ws_ticket import SPICE_CHANNELS, TICKET_TTL_SECONDS
from app.core.ws_ticket_store import TicketBudgetExceeded, TicketStoreUnavailable, get_ws_ticket_store
from app.middleware.security import count_console_link_miss
from app.models.ws_ticket_schemas import WsTicketResponse
from app.services import key_console_gate
from app.services.migration_fence import MigrationFenceConflict, assert_instance_not_migration_fenced
from app.services.spice_session import new_group

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/console-launch", tags=["Console links"])

AUDIT_LAUNCH = "integration.instance.console_launch"

LINK_INVALID = "This console link has already been used or has expired. Open the console again from where you started."
SESSION_ENDED = "This console session has ended. Open the console again from where you started."
ACCESS_ENDED = (
    "This console is no longer available to you. Open it again from where you started, or contact your provider."
)
FENCED = "This server is being moved right now. Try again when the move has finished."
UNAVAILABLE = "The console cannot be opened right now. Try again shortly."
TOO_MANY = "Too many connections in the last minute. Wait a moment, then try again."


class RedeemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=20, max_length=128, description="The token from the link's fragment")


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session: str = Field(..., min_length=20, max_length=128, description="The session from POST /console-launch/redeem")


class ConsoleLaunchSession(BaseModel):
    """What the customer's page needs to open its console, and no more.

    important: no cluster id or project. Those name the operator's estate, and the page has no use
    for them: its sockets (routers/console_link_sockets.py) take the target from the ticket.
    """

    session: str = Field(..., description="Keep it for this tab only; it asks for socket tickets")
    expires_at: float = Field(..., description="Unix time the session and everything opened from it end")
    kind: Literal["console", "terminal"]
    console_type: Optional[Literal["vga", "console"]] = None
    instance: str
    instance_type: str


NO_STORE = {"Cache-Control": "no-store"}


def _refuse(status_code: int, code: str, message: str, **headers: str) -> HTTPException:
    return HTTPException(
        status_code=status_code, detail={"code": code, "message": message}, headers={**NO_STORE, **headers},
    )


class _Refusal(HTTPException):
    """A refusal in the customer's words that keeps the key's own reason for the audit trail."""

    def __init__(self, status_code: int, code: str, message: str, reason: Any) -> None:
        super().__init__(status_code=status_code, detail={"code": code, "message": message}, headers=dict(NO_STORE))
        self.reason = str(reason)[:500]


def _miss(request: Request, code: str, message: str) -> HTTPException:
    """The refusal for a token that named nothing, after counting it (middleware/security.py)."""
    client_ip = str(getattr(request.state, "client_ip", None) or (request.client.host if request.client else "unknown"))
    retry_after = count_console_link_miss(client_ip)
    if retry_after is not None:
        return _refuse(429, "too_many_connections", TOO_MANY, **{"Retry-After": str(retry_after)})
    return _refuse(401, code, message)


def _key_of(grant: console_launch.KeyConsoleGrant) -> Dict[str, Any]:
    """The key as the audit helper reads it."""
    return {"id": grant.key_id, "app_name": grant.app_name}


async def _audit(
    grant: console_launch.KeyConsoleGrant, result: str, error: Optional[str] = None, *, step: str = "redeem",
) -> None:
    from app.routers.integrations import _audit_key_action

    org_id, org_slug = await key_console_gate.cluster_org(str(grant.target.host))
    _audit_key_action(
        _key_of(grant), action=AUDIT_LAUNCH, target_id=str(grant.target.instance),
        cluster_id=str(grant.target.host), project=grant.target.project, result=result,
        details={
            "step": step, "kind": grant.kind, "console_type": grant.target.console_type,
            "subject": grant.subject.to_dict(),
        },
        external_user_email=grant.subject.email, error_message=error,
        target_organization_id=org_id, target_organization_slug=org_slug,
    )


async def _still_allowed(grant: console_launch.KeyConsoleGrant) -> None:
    """The key check, answered in the customer's terms."""
    try:
        await key_console_gate.check_key_console(
            grant.key_id, cluster_id=str(grant.target.host), project=str(grant.target.project),
            marker=grant.credential_marker,
        )
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise _refuse(503, "unavailable", UNAVAILABLE) from None
        logger.info("Console link refused for key %s: %s", grant.key_id, exc.status_code)
        raise _Refusal(403, "access_ended", ACCESS_ENDED, exc.detail) from None


@router.post("/redeem", response_model=ConsoleLaunchSession, status_code=status.HTTP_201_CREATED)
async def redeem_console_link(
    body: RedeemRequest, request: Request, response: Response, _: None = Depends(check_read_only_mode),
) -> ConsoleLaunchSession:
    """Spend a console link and open its session. 401 for a link used, expired or unknown."""
    response.headers.update(NO_STORE)
    grant = await console_launch.redeem_launch(body.token)
    if grant is None:
        raise _miss(request, "link_invalid", LINK_INVALID)
    try:
        await _still_allowed(grant)
        try:
            await assert_instance_not_migration_fenced(
                cluster_id=str(grant.target.host), project=str(grant.target.project),
                instance_name=str(grant.target.instance),
            )
        except MigrationFenceConflict:
            raise _refuse(409, "migration_in_progress", FENCED) from None
    except HTTPException as refusal:
        if refusal.status_code < 500:
            await _audit(grant, "failure", getattr(refusal, "reason", None) or str(refusal.detail)[:500])
        raise
    try:
        token, session = await console_launch.open_session(grant)
    except TicketBudgetExceeded:
        raise _refuse(429, "too_many_connections", TOO_MANY, **{"Retry-After": "60"}) from None
    except TicketStoreUnavailable:
        raise _refuse(503, "unavailable", UNAVAILABLE) from None
    await _audit(grant, "success")
    return ConsoleLaunchSession(
        session=token,
        expires_at=float(session.expires_at or 0),
        kind=session.kind,
        console_type=session.target.console_type,
        instance=str(session.target.instance),
        instance_type=session.instance_type,
    )


@router.post("/tickets", response_model=WsTicketResponse, status_code=status.HTTP_201_CREATED)
async def mint_console_link_tickets(body: SessionRequest, request: Request, response: Response) -> WsTicketResponse:
    """Socket tickets for the session's one instance and kind, one per display channel for vga."""
    response.headers.update(NO_STORE)
    try:
        found = await console_launch.read_session(body.session)
    except TicketStoreUnavailable:
        raise _refuse(503, "unavailable", UNAVAILABLE) from None
    if found is None:
        raise _miss(request, "session_ended", SESSION_ENDED)
    digest, grant = found
    try:
        await _still_allowed(grant)
    except _Refusal as refusal:
        # The key may no longer open it: the session ends for good, so restoring the key's access
        # later does not revive a link already handed out.
        await console_launch.end_session(digest)
        await _audit(grant, "failure", refusal.reason, step="tickets")
        raise
    claims = console_launch.ticket_claims(grant, digest)
    spice = grant.kind == "console" and grant.target.console_type == "vga"
    if spice:
        claims = replace(claims, group=new_group())
    encoded = claims.to_json()
    count = SPICE_CHANNELS if spice else 1
    store = get_ws_ticket_store()
    try:
        tickets = [await store.mint(f"console-session:{digest}", encoded) for _ in range(count)]
    except TicketBudgetExceeded:
        raise _refuse(429, "too_many_connections", TOO_MANY, **{"Retry-After": "60"}) from None
    except TicketStoreUnavailable:
        raise _refuse(503, "unavailable", UNAVAILABLE) from None
    return WsTicketResponse(ticket=tickets[0], tickets=tickets if count > 1 else None, expires_in=TICKET_TTL_SECONDS)
