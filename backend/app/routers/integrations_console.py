"""POST /integrations/console-tickets: a one-time link into a customer's console or terminal.

A billing integration calls this with its key when a customer clicks "Open console" in its client
area, then sends the customer's browser to `launch_url`. The link opens once, within
INTEGRATION_CONSOLE_LAUNCH_TTL_SECONDS, for the one instance and kind named here, and needs no
dashboard login. What happens after it is opened is in core/console_launch.py.

important: `console.open` is a guest-access capability, so a key issued before it existed never
holds it, and the grant must reach `write` on the cluster (services/key_console_gate.py). The
subject is recorded with every step, never trusted as identity: the key is the actor.
"""

import ipaddress
import logging
import time
import unicodedata
from urllib.parse import urlsplit
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core import console_launch
from app.core.config import get_settings
from app.core.dependencies import check_read_only_mode
from app.core.lxd_names import LXD_NAME_PATTERN
from app.core.ws_ticket import WsTarget
from app.core.ws_ticket_store import TicketBudgetExceeded, TicketStoreUnavailable
from app.routers.integrations import _audit_key_action, require_explicit_capability
from app.services import key_console_gate, key_console_instance
from app.services.migration_fence import MigrationFenceConflict, assert_instance_not_migration_fenced

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["Integrations - External"])

LAUNCH_PATH = "/console-launch"
# Unicode categories refused in a subject: controls, format characters (bidi, zero-width), line and
# paragraph separators, surrogates and private use.
_UNPRINTABLE = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co"})
AUDIT_MINT = "integration.instance.console_ticket"


class ConsoleTicketSubject(BaseModel):
    """The integration's customer, recorded beside every step. At least one field."""

    model_config = ConfigDict(extra="forbid")

    external_id: Optional[str] = Field(
        None, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$",
        description="The customer's id in the integration, for example a billing client id",
    )
    # A record of who the integration says opened the console, not an address anyone writes to:
    # shaped like one, without whitespace or control characters, and not checked further, so a
    # customer whose billing address a strict validator dislikes still gets a console.
    email: Optional[str] = Field(
        None, min_length=3, max_length=320, pattern=r"^[^\s@\x00-\x1f\x7f]{1,64}@[^\s@\x00-\x1f\x7f]{1,255}$",
        description="The customer's email, as the integration knows it",
    )

    @field_validator("external_id", "email")
    @classmethod
    def _printable(cls, value: Optional[str]) -> Optional[str]:
        # The subject is shown to operators ("<customer> via <key>"): a bidi override, a zero-width
        # or a C1 control would let a key holder make one customer read as another.
        if value is not None and any(unicodedata.category(ch) in _UNPRINTABLE for ch in value):
            raise ValueError("must not contain control, format or separator characters")
        return value

    @model_validator(mode="after")
    def _names_someone(self) -> "ConsoleTicketSubject":
        if not self.external_id and not self.email:
            raise ValueError("subject needs external_id, email or both")
        return self


class ConsoleTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cluster_id: str = Field(..., min_length=1, max_length=253, description="Registered Cluster identifier")
    project: str = Field("default", pattern=LXD_NAME_PATTERN, description="LXD project name")
    instance: str = Field(..., pattern=LXD_NAME_PATTERN, description="Instance name")
    kind: Literal["console", "terminal"] = Field(
        ..., description="console: the instance's display or serial console; terminal: a shell inside it",
    )
    console_type: Optional[Literal["vga", "console"]] = Field(
        None,
        description=(
            "For kind=console only. vga is the graphical display (virtual machines), console the "
            "serial console. Defaults to vga for a virtual machine and console for a container."
        ),
    )
    session_minutes: Optional[int] = Field(
        None, ge=1, le=1440,
        description="How long the opened session may last. Capped at INTEGRATION_CONSOLE_SESSION_MAX_MINUTES.",
    )
    subject: ConsoleTicketSubject

    @model_validator(mode="after")
    def _console_type_only_for_console(self) -> "ConsoleTicketRequest":
        if self.kind == "terminal" and self.console_type is not None:
            raise ValueError("console_type applies to kind=console only")
        return self


class ConsoleTicketResponse(BaseModel):
    launch_url: str = Field(..., description="Send the customer's browser here. It opens once.")
    expires_in: int = Field(..., description="Seconds the link can still be opened")
    session_max_seconds: int = Field(..., description="The longest the opened session lasts")
    kind: Literal["console", "terminal"]
    console_type: Optional[Literal["vga", "console"]] = None
    cluster_id: str
    project: str
    instance: str
    instance_type: str = Field(..., description="virtual-machine or container")


_refuse = key_console_instance.refusal


def _console_type(body: ConsoleTicketRequest, instance_type: str) -> Optional[str]:
    if body.kind == "terminal":
        return None
    is_vm = instance_type == "virtual-machine"
    chosen = body.console_type or ("vga" if is_vm else "console")
    if chosen == "vga" and not is_vm:
        raise _refuse(
            "console_type_unavailable", 422,
            "A container has no graphical display. Ask for console_type=console or a terminal.",
        )
    return chosen


def _not_public(host: Optional[str]) -> bool:
    """localhost, or an address literal no one outside this network routes to (loopback,
    private, link-local, the tailnet's 100.64/10). A host name is treated as public."""
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def _dashboard_url() -> str:
    """The dashboard origin links point at.

    important: https for a public address. The page sends the link's token and then the session
    token to the server, and both open a root shell or a console. Plain http is left to DEBUG and
    to address literals that only this network reaches (a LAN, or a tailnet that encrypts itself).
    """
    settings = get_settings()
    base = (settings.public_dashboard_url or "").strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        raise _refuse(
            "console_links_not_configured", 503,
            "This deployment has no PUBLIC_DASHBOARD_URL, so it cannot hand out console links.",
        )
    if base.startswith("http://") and not (settings.debug or _not_public(urlsplit(base).hostname)):
        raise _refuse(
            "console_links_not_configured", 503,
            "PUBLIC_DASHBOARD_URL is not https, so this deployment cannot hand out console links.",
        )
    return base


def _requested(raw: Any, field: str) -> Optional[str]:
    value = raw.get(field) if isinstance(raw, dict) else None
    return value if isinstance(value, str) and 0 < len(value) <= 253 else None


async def _audit_refused_capability(request: Request, api_key: Dict[str, Any], refusal: HTTPException) -> None:
    """A key without console.open asked for a console: kept in the activity log, as a refused
    reach inside a guest is on the raw proxy. The body is read only for where it pointed."""
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001 - a body that is not JSON still gets its 403
        raw = None
    cluster_id = _requested(raw, "cluster_id")
    org_id, org_slug = await key_console_gate.cluster_org(cluster_id) if cluster_id else (None, None)
    _audit_key_action(
        api_key, action=AUDIT_MINT, target_id=_requested(raw, "instance"), cluster_id=cluster_id,
        project=_requested(raw, "project"), result="failure", details={"kind": _requested(raw, "kind")},
        error_message=str(refusal.detail)[:500],
        target_organization_id=org_id, target_organization_slug=org_slug,
    )


@router.post(
    "/console-tickets",
    response_model=ConsoleTicketResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Mint a one-time console or terminal link for a customer",
    description=(
        "Returns a link that opens the console or a terminal of one instance, once, within "
        "`expires_in` seconds, without a dashboard login. Requires the `console.open` capability "
        "and `write` on the cluster for the project."
    ),
)
async def create_console_ticket(
    body: ConsoleTicketRequest,
    response: Response,
    api_key: Dict[str, Any] = Depends(
        require_explicit_capability("console.open", on_refusal=_audit_refused_capability),
    ),
    # The dependency above already refused a request without it; optional here so this
    # parameter can never answer a validation 422 of its own.
    x_api_key_secret: str = Header("", alias="X-API-Key-Secret", include_in_schema=False),
    _: None = Depends(check_read_only_mode),
) -> ConsoleTicketResponse:
    response.headers["Cache-Control"] = "no-store"
    subject = console_launch.ConsoleSubject(
        external_id=body.subject.external_id, email=body.subject.email,
    )
    audit_details: Dict[str, Any] = {"kind": body.kind, "subject": subject.to_dict()}
    # Named so the tenant's own view of the audit shows a key reaching into its instances.
    org_id, org_slug = await key_console_gate.cluster_org(body.cluster_id)

    def audit(result: str, error: Optional[str] = None, **extra: Any) -> None:
        _audit_key_action(
            api_key, action=AUDIT_MINT, target_id=body.instance, cluster_id=body.cluster_id,
            project=body.project, result=result, details={**audit_details, **extra},
            external_user_email=subject.email, error_message=error,
            target_organization_id=org_id, target_organization_slug=org_slug,
        )

    try:
        await key_console_gate.assert_may_open_console(api_key, body.cluster_id, body.project)
        base = _dashboard_url()
        facts = await key_console_instance.instance_facts(body.cluster_id, body.project, body.instance)
        if facts.status_code != key_console_instance.RUNNING:
            raise _refuse(
                "instance_not_running", 409,
                f"Instance '{body.instance}' is {facts.status.lower()}. Start it, then ask for a link again.",
            )
        console_type = _console_type(body, facts.instance_type)
        try:
            await assert_instance_not_migration_fenced(
                cluster_id=body.cluster_id, project=body.project, instance_name=body.instance,
            )
        except MigrationFenceConflict as exc:
            raise HTTPException(status_code=409, detail=exc.detail) from exc
    except HTTPException as refusal:
        if refusal.status_code < 500:
            audit("failure", str(refusal.detail)[:500])
        raise

    limit = int(get_settings().integration_console_session_max_minutes) * 60
    session_seconds = min(limit, body.session_minutes * 60) if body.session_minutes else limit
    grant = console_launch.KeyConsoleGrant(
        key_id=str(api_key.get("id") or ""),
        app_name=api_key.get("app_name"),
        credential_marker=key_console_gate.marker_for_secret(x_api_key_secret),
        kind=body.kind,
        target=WsTarget(host=body.cluster_id, project=body.project, instance=body.instance, console_type=console_type),
        subject=subject,
        session_seconds=session_seconds,
        instance_type=facts.instance_type,
        instance_uuid=facts.uuid,
        minted_at=time.time(),
    )
    try:
        token = await console_launch.mint_launch(grant)
    except TicketBudgetExceeded:
        raise HTTPException(
            status_code=429, detail="Too many console links minted in the last minute. Try again shortly.",
            headers={"Retry-After": "60"},
        ) from None
    except TicketStoreUnavailable:
        raise HTTPException(
            status_code=503, detail="Console links cannot be made right now. Try again shortly.",
        ) from None

    audit("success", console_type=console_type, session_seconds=session_seconds)
    return ConsoleTicketResponse(
        launch_url=f"{base}{LAUNCH_PATH}#{token}",
        expires_in=int(get_settings().integration_console_launch_ttl_seconds),
        session_max_seconds=session_seconds,
        kind=body.kind,
        console_type=console_type,
        cluster_id=body.cluster_id,
        project=body.project,
        instance=body.instance,
        instance_type=facts.instance_type,
    )
