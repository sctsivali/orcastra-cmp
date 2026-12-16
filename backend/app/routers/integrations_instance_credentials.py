"""POST /integrations/instance-credentials: an app's generated credentials, read from its guest.

A billing integration sells an instance with an app pre-installed. The app writes its first-login
credentials to a known file on first boot; the integration polls this endpoint until `ready` and
shows the customer the fields. The caller names a source by id. The path, the format and the keys
returned are an Administrator's allow-list (services/instance_credentials/sources.py), so a key can
never read a file nobody listed.

important: `instance.credentials` is a guest-access capability, so a key issued before it existed
never holds it, and the grant must reach `write` on the cluster: a secret read is an escalation
(the reason Kubernetes keeps Secrets out of its `view` role), and it is the level `console.open`
asks. Values never reach a log, an audit record or an error body; the audit names the keys read.
"""

import logging
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_key_capabilities import assert_explicit_capability
from app.core.api_key_permissions import assert_cluster_permission
from app.core.database import get_db
from app.core.lxd_names import LXD_NAME_PATTERN
from app.routers.integrations import _audit_key_action, require_explicit_capability
from app.services import key_console_gate
from app.services.instance_credentials import budget, reading, sources

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["Integrations - External"])

REQUIRED_PERMISSION = "write"
AUDIT_READ = "integration.instance.credentials_read"
NOT_READY_RETRY_SECONDS = 10
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class InstanceCredentialsRequest(BaseModel):
    # important: `extra="forbid"` is half of "no path by construction": a `path` field is a 422,
    # not silently ignored, so an integrator who tries one learns at once that it cannot.
    model_config = ConfigDict(extra="forbid")

    cluster_id: str = Field(..., min_length=1, max_length=253, description="Registered Cluster identifier")
    project: str = Field("default", pattern=LXD_NAME_PATTERN, description="LXD project name")
    instance: str = Field(..., pattern=LXD_NAME_PATTERN, description="Instance name")
    source_id: str = Field(
        ..., pattern=sources.SOURCE_ID_PATTERN, description="Id of a credential source an Administrator configured",
    )


class InstanceCredentialsResponse(BaseModel):
    ready: Literal[True] = True
    source_id: str
    cluster_id: str
    project: str
    instance: str
    fields: Dict[str, str] = Field(..., description="Each configured key and its value, as the guest wrote it")


class InstanceCredentialsNotReady(BaseModel):
    ready: Literal[False] = False
    reason: Literal["file_missing", "file_incomplete", "keys_missing", "instance_not_running", "guest_agent_unavailable"]
    message: str
    missing_keys: Optional[List[str]] = Field(None, description="For keys_missing: the configured keys not written yet")
    retry_after: int = Field(..., description="Seconds to wait before asking again")


class CredentialSourceSummary(BaseModel):
    id: str
    label: str
    format: Literal["env", "json", "ini"]
    keys: List[str]


class CredentialSourceList(BaseModel):
    sources: List[CredentialSourceSummary]


def _requested(raw: Any, field: str) -> Optional[str]:
    value = raw.get(field) if isinstance(raw, dict) else None
    return value if isinstance(value, str) and 0 < len(value) <= 253 else None


async def _audit_refused_capability(request: Request, api_key: Dict[str, Any], refusal: HTTPException) -> None:
    """A key without the capability asked for credentials: kept in the activity log, as a refused
    reach inside a guest is on the raw proxy. The body is read only for where it pointed."""
    if request.method != "POST":
        return
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001 - a body that is not JSON still gets its 403
        raw = None
    cluster_id = _requested(raw, "cluster_id")
    org_id, org_slug = await key_console_gate.cluster_org(cluster_id) if cluster_id else (None, None)
    _audit_key_action(
        api_key, action=AUDIT_READ, target_id=_requested(raw, "instance") or "", cluster_id=cluster_id or "",
        project=_requested(raw, "project"), result="failure", details={"source_id": _requested(raw, "source_id")},
        error_message=str(refusal.detail)[:500], target_organization_id=org_id, target_organization_slug=org_slug,
    )


async def assert_may_read_credentials(api_key: Dict[str, Any], cluster_id: str, project: str) -> None:
    """The grant half: the capability, `write` on the cluster, the project, and the cluster's state."""
    from app.services.integration_cluster_checks import refuse_a_cluster_not_registered
    from app.services.key_default_view_only import refuse_key_default_operation
    from app.services.key_paid_term import refuse_guest_reach_in_retention

    assert_explicit_capability(api_key, "instance.credentials")
    grant = assert_cluster_permission(api_key, cluster_id, REQUIRED_PERMISSION)
    projects = grant.get("projects", ["default"]) or []
    if project not in projects and "*" not in projects:
        raise HTTPException(status_code=403, detail=f"No permission for project {project}")
    await refuse_a_cluster_not_registered(cluster_id)
    # Reaching inside a guest, which a view-only `default` refuses.
    await refuse_key_default_operation(api_key, cluster_id, [project])
    refuse_guest_reach_in_retention(api_key, cluster_id)


def _not_ready(outcome: reading.Outcome) -> JSONResponse:
    body = InstanceCredentialsNotReady(
        reason=outcome.reason,  # type: ignore[arg-type]
        message=outcome.message,
        missing_keys=outcome.missing or None,
        retry_after=NOT_READY_RETRY_SECONDS,
    )
    return JSONResponse(
        status_code=409, content=body.model_dump(exclude_none=True),
        headers={**_NO_STORE, "Retry-After": str(NOT_READY_RETRY_SECONDS)},
    )


@router.post(
    "/instance-credentials",
    response_model=InstanceCredentialsResponse,
    responses={409: {"model": InstanceCredentialsNotReady, "description": "Not written yet: ask again after retry_after"}},
    summary="Read an app's generated credentials from an instance",
    description=(
        "Reads the keys of one credential source (an Administrator's allow-list of guest files) "
        "from one instance. Answers 409 with `ready: false` until the guest has written them; poll "
        "after `retry_after` seconds. Requires the `instance.credentials` capability and `write` on "
        "the cluster for the project."
    ),
)
async def read_instance_credentials(
    body: InstanceCredentialsRequest,
    response: Response,
    api_key: Dict[str, Any] = Depends(require_explicit_capability("instance.credentials", on_refusal=_audit_refused_capability)),
    db: AsyncSession = Depends(get_db),
):
    response.headers.update(_NO_STORE)
    # Named so the tenant's own view of the audit shows a key reaching into its instances.
    org_id, org_slug = await key_console_gate.cluster_org(body.cluster_id)

    def audit(result: str, error: Optional[str] = None, **details: Any) -> None:
        _audit_key_action(
            api_key, action=AUDIT_READ, target_id=body.instance, cluster_id=body.cluster_id,
            project=body.project, result=result, details={"source_id": body.source_id, **details},
            error_message=error, target_organization_id=org_id, target_organization_slug=org_slug,
        )

    try:
        await assert_may_read_credentials(api_key, body.cluster_id, body.project)
        spec = await sources.enabled_spec(db, body.source_id)
        if spec is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "source_not_found", "message": f"No enabled credential source '{body.source_id}'."},
            )
    except HTTPException as refusal:
        if refusal.status_code < 500:
            audit("failure", str(refusal.detail)[:500])
        raise

    # The spec is a detached copy, so the pooled connection goes back before the guest read, which
    # can take as long as the guest makes it.
    await db.close()

    try:
        budget.spend_key_read(str(api_key.get("id") or ""), body.cluster_id, body.project, body.instance)
    except HTTPException as refusal:
        # Recorded, so a key sweeping instances shows in the audit by its refusals too.
        detail = refusal.detail if isinstance(refusal.detail, dict) else {}
        audit("denied", str(detail.get("code") or refusal.status_code))
        raise

    try:
        outcome = await reading.read_source(spec, body.cluster_id, body.project, body.instance)
    except HTTPException as refusal:
        # The reason code only: a 422's message names a configured key at most, never a value.
        detail = refusal.detail if isinstance(refusal.detail, dict) else {}
        audit("failure", str(detail.get("code") or refusal.status_code), reason=detail.get("reason"))
        raise

    if not outcome.ready:
        # Not audited: an integration polls this every few seconds until the app has written its
        # file, and the per-instance budget bounds that. Reads, refusals and failures are.
        return _not_ready(outcome)
    audit("success", keys=sorted(outcome.fields))
    return InstanceCredentialsResponse(
        source_id=spec.id, cluster_id=body.cluster_id, project=body.project, instance=body.instance,
        fields=outcome.fields,
    )


@router.get(
    "/instance-credentials/sources",
    response_model=CredentialSourceList,
    summary="List the credential sources a key may read",
    description=(
        "The enabled credential sources: id, label, format and the keys each returns. Paths are not "
        "shown. Requires the `instance.credentials` capability."
    ),
)
async def list_credential_sources_for_key(
    response: Response,
    api_key: Dict[str, Any] = Depends(require_explicit_capability("instance.credentials", on_refusal=_audit_refused_capability)),
    db: AsyncSession = Depends(get_db),
) -> CredentialSourceList:
    response.headers["Cache-Control"] = "no-store"
    specs = await sources.enabled_specs(db)
    return CredentialSourceList(sources=[CredentialSourceSummary(**item) for item in sources.public_view(specs)])
