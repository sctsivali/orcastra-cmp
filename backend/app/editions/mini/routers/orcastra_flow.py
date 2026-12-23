"""Settings > Orcastra Flow: connect this Mini to the official Orcastra add-on, see it, disconnect.

Administrators only. The browser leaves for Flow with a PKCE challenge and comes back to the
dashboard page /orcastra-flow/callback, which posts the code here; the exchange is an outbound
call from this backend. See app/editions/mini/flow_connect.py for the files it keeps.
"""

from __future__ import annotations

import logging
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.auth import AuthenticatedUser
from app.core.config import get_settings
from app.core.dependencies import check_read_only_mode, require_admin
from app.editions.mini import flow_connect
from app.editions.mini.audit import security_event
from app.editions.mini.settings import mini_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/orcastra-flow", tags=["Orcastra Flow"])

_TIMEOUT = httpx.Timeout(15.0, connect=5.0)


class FlowStatus(BaseModel):
    connected: bool
    flow_url: str
    slug: Optional[str] = None
    public_url: Optional[str] = None
    connected_at: Optional[int] = None
    connected_by: Optional[str] = None
    tunnel: str = "unknown"
    agent_seen_at: Optional[int] = None
    pending: bool = False


class ConnectRequest(BaseModel):
    instance_name: str = Field(default="", max_length=80)


class ConnectStart(BaseModel):
    authorize_url: str


class ConnectComplete(BaseModel):
    code: str = Field(min_length=8, max_length=512)
    state: str = Field(min_length=16, max_length=256)


def _refuse(exc: flow_connect.FlowConnectError) -> HTTPException:
    return HTTPException(exc.status, detail=exc.message)


def _actor(user: AuthenticatedUser) -> str:
    return str(getattr(user, "email", None) or getattr(user, "sub", None) or "admin")


def _status() -> FlowStatus:
    ms = mini_settings()
    return FlowStatus(**flow_connect.status(ms.flow_state_dir, ms.flow_url))


@router.get("", response_model=FlowStatus)
async def flow_status(_user: AuthenticatedUser = Depends(require_admin())) -> FlowStatus:
    return _status()


@router.post("/connect", response_model=ConnectStart, dependencies=[Depends(check_read_only_mode)])
async def connect_start(body: ConnectRequest, user: AuthenticatedUser = Depends(require_admin())) -> ConnectStart:
    ms = mini_settings()
    try:
        url = flow_connect.start(
            state_dir=ms.flow_state_dir, flow_url=ms.flow_url, client_id=ms.flow_client_id,
            dashboard_url=get_settings().public_api_base_url, started_by=_actor(user),
            instance_name=body.instance_name.strip(),
        )
    except flow_connect.FlowConnectError as exc:
        raise _refuse(exc)
    await security_event("orcastra_flow.connect_start", target_type="orcastra_flow", target_id="-",
                         actor_user_id=_actor(user))
    return ConnectStart(authorize_url=url)


async def _exchange(ms, pending: dict, code: str) -> dict:
    base = flow_connect.flow_base(ms.flow_url)
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": pending["code_verifier"],
        "redirect_uri": pending["redirect_uri"],
        "client_id": ms.flow_client_id,
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, trust_env=False) as client:
            response = await client.post(f"{base}/api/connect/v1/token", json=payload,
                                         headers={"Accept": "application/json"})
    except httpx.HTTPError:
        raise flow_connect.FlowConnectError(502, "flow_unreachable", "Orcastra Flow could not be reached. Try again.")
    if response.status_code in (400, 401, 403):
        raise flow_connect.FlowConnectError(400, "code_refused", "Orcastra Flow refused the code. Start again.")
    if response.status_code != 200:
        raise flow_connect.FlowConnectError(502, "flow_error", "Orcastra Flow could not finish the connection.")
    try:
        return response.json()
    except ValueError:
        raise flow_connect.FlowConnectError(502, "bad_grant", "Orcastra Flow answered with something unexpected.")


@router.post("/connect/complete", response_model=FlowStatus, dependencies=[Depends(check_read_only_mode)])
async def connect_complete(body: ConnectComplete, user: AuthenticatedUser = Depends(require_admin())) -> FlowStatus:
    ms = mini_settings()
    actor = _actor(user)
    try:
        pending = flow_connect.take_pending(state_dir=ms.flow_state_dir, state=body.state, caller=actor)
        grant = flow_connect.validate_grant(await _exchange(ms, pending, body.code), ms.flow_gateway_domain)
        connection = flow_connect.store_connection(state_dir=ms.flow_state_dir, flow_url=ms.flow_url,
                                                   grant=grant, connected_by=actor)
    except flow_connect.FlowConnectError as exc:
        await security_event("orcastra_flow.connect", target_type="orcastra_flow", target_id="-",
                             result="failure", actor_user_id=actor, details={"reason": exc.code})
        raise _refuse(exc)
    await security_event("orcastra_flow.connect", target_type="orcastra_flow", target_id=connection["instance_id"],
                         actor_user_id=actor, severity="critical",
                         details={"slug": connection["slug"], "public_url": connection["public_url"]})
    return _status()


@router.post("/disconnect", response_model=FlowStatus, dependencies=[Depends(check_read_only_mode)])
async def disconnect(user: AuthenticatedUser = Depends(require_admin())) -> FlowStatus:
    """Forget the credentials here first (the tunnel stops), then tell Flow, best effort."""
    ms = mini_settings()
    token = flow_connect.agent_token(ms.flow_state_dir)
    before = flow_connect.status(ms.flow_state_dir, ms.flow_url)
    if not before["connected"] and not before["pending"]:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This Mini is not connected.")
    flow_connect.forget_connection(ms.flow_state_dir)
    revoked = False
    if token:
        try:
            base = flow_connect.flow_base(before.get("flow_url") or ms.flow_url)
            async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, trust_env=False) as client:
                response = await client.post(f"{base}/api/connect/v1/instances/self/revoke",
                                             headers={"Authorization": f"Bearer {token}"})
            revoked = response.status_code in (200, 204, 404)
        except (httpx.HTTPError, flow_connect.FlowConnectError):
            revoked = False
    await security_event("orcastra_flow.disconnect", target_type="orcastra_flow", target_id=str(before.get("slug") or "-"),
                         actor_user_id=_actor(user), severity="critical", details={"revoked_at_flow": revoked})
    return _status()


def bootstrap_refusal(request: Request) -> Optional[str]:
    """Why enrolling the first Administrator is refused for this request, or None.

    Break-glass stays on the LAN: nginx marks every request it forwards with X-Orcastra-Via (lan
    on 443, flow on the tunnel's 8443). Through the tunnel enrollment is always refused, and once
    this Mini is connected only a request nginx marked lan may enroll.
    """
    via = (request.headers.get("x-orcastra-via") or "").strip().lower()
    if via == "flow":
        return "The first Administrator can only be enrolled from the local network."
    if flow_connect.is_connected(mini_settings().flow_state_dir) and via != "lan":
        return "The first Administrator can only be enrolled from the local network."
    return None
