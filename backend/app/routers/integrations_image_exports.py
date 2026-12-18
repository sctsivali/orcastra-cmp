"""GET /integrations/image-exports/{fingerprint}: stream one private image out of a cluster.

OrcaHub's Off-site Archive publishes a stopped instance (or a snapshot of one) to a private image
through the raw proxy, downloads the image here, and encrypts it on its own side before it leaves
for off-site storage. The raw proxy cannot carry the download: it answers JSON, capped in size.

important: an image is a whole guest disk, so this route reaches inside a guest and needs the
explicit `image.export` capability, which no legacy key holds and no application type seeds. It is
narrower than `instance.files`: it reads an image already in the store, cannot name a guest path
and cannot write anything. The raw proxy's own export path keeps costing `instance.files`
(core/guest_data_export.py), so holding `image.export` never opens that one.

Only unified images stream. A split image would arrive as multipart/form-data that a reader cannot
import again as one file, and every image published from an instance is unified.

Exports are bounded three ways: a per-key hourly start budget shared by every worker (fails closed,
as a start hands out a whole disk), a per-worker cap on concurrent streams (each holds a cluster
connection for as long as the download takes), and a size ceiling. The caller checks the bytes it
received against the fingerprint: a unified image's fingerprint is the SHA-256 of its file.
"""

import asyncio
import logging
import re
from typing import Any, AsyncIterator, Dict, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.core.api_key_capabilities import project_grant_is_unrestricted
from app.core.api_key_permissions import assert_cluster_permission
from app.core.config import get_settings
from app.core.lxd_names import LXD_NAME_PATTERN
from app.middleware.security import _shared_allow
from app.routers.integrations import _audit_key_action, require_explicit_capability
from app.services import key_console_gate
from app.services.lxd_service import get_lxd_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["Integrations - External"])

CAPABILITY = "image.export"
# A whole disk leaving the cluster is an escalation over reading inventory, the level
# `instance.credentials` and `console.open` ask too.
REQUIRED_PERMISSION = "write"
AUDIT_EXPORT = "integration.image.export"
CHUNK_BYTES = 1024 * 1024
BUDGET_WINDOW_SECONDS = 3600
BUSY_RETRY_SECONDS = 30
_CONNECT_TIMEOUT = 5
_METADATA_TIMEOUT = 60
_FINGERPRINT = re.compile(r"^[a-f0-9]{64}$")
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

# Streams this worker is relaying now. Read and changed only on the event loop, with no await
# between the check and the increment, so it needs no lock.
_active = 0


def _requested(request: Request, field: str) -> Optional[str]:
    value = request.query_params.get(field)
    return value if value and len(value) <= 253 else None


async def _audit_refused_capability(request: Request, api_key: Dict[str, Any], refusal: HTTPException) -> None:
    """A key without the capability asked for an image: kept in the activity log, as a refused
    reach inside a guest is on the raw proxy."""
    cluster_id = _requested(request, "cluster_id")
    org_id, org_slug = await key_console_gate.cluster_org(cluster_id) if cluster_id else (None, None)
    _audit_key_action(
        api_key, action=AUDIT_EXPORT, target_id=request.path_params.get("fingerprint", "")[:64],
        cluster_id=cluster_id or "", project=_requested(request, "project"), result="failure",
        error_message=str(refusal.detail)[:500], target_organization_id=org_id, target_organization_slug=org_slug,
    )


async def assert_may_export(api_key: Dict[str, Any], cluster_id: str, project: str) -> None:
    """The grant half: `write` on the cluster, the project, and the cluster's and key's state."""
    from app.services.integration_cluster_checks import refuse_a_cluster_not_registered
    from app.services.key_default_view_only import refuse_key_default_operation
    from app.services.key_paid_term import refuse_guest_reach_in_retention

    grant = assert_cluster_permission(api_key, cluster_id, REQUIRED_PERMISSION)
    projects = grant.get("projects", ["default"]) or []
    if not project_grant_is_unrestricted(projects) and project not in projects:
        raise HTTPException(status_code=403, detail=f"No permission for project {project}")
    await refuse_a_cluster_not_registered(cluster_id)
    # A view-only `default` refuses anything that reaches inside a guest.
    await refuse_key_default_operation(api_key, cluster_id, [project])
    refuse_guest_reach_in_retention(api_key, cluster_id)


def _spend_start(key_id: str) -> None:
    """One export start against the key's hourly budget. Fails CLOSED: a start hands out a whole
    disk, so a minute of refusals while the shared store is down costs less than no ceiling."""
    allowed = _shared_allow(
        f"image-export:key:{key_id}", get_settings().image_export_starts_per_key_per_hour, BUDGET_WINDOW_SECONDS,
    )
    if allowed is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "budget_unavailable", "message": "Image exports are paused for a moment. Try again shortly."},
            headers={"Retry-After": "60"},
        )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": "Too many image exports for this key. Try again later."},
            headers={"Retry-After": str(BUDGET_WINDOW_SECONDS)},
        )


def _cluster_session(cluster_id: str) -> Tuple[str, Any]:
    """The cluster's API endpoint and its authenticated HTTP session."""
    client = get_lxd_service().connection_manager.get_client(cluster_id)
    if client is None:
        raise HTTPException(status_code=503, detail={"code": "cluster_unreachable", "message": "The cluster did not answer."})
    return client.api._api_endpoint, client.api.session


def _open_export(cluster_id: str, project: str, fingerprint: str) -> Tuple[Any, Dict[str, Any]]:
    """Read the image's record, then open its export as a stream. Blocking: run in a thread.

    Mirrors the low-level session the image import uses (routers/image_uploads.py), so the export
    reads from the same project scope an import or a publish writes to.
    """
    settings = get_settings()
    endpoint, session = _cluster_session(cluster_id)
    project_q = f"?project={quote(project, safe='')}" if project and project != "default" else ""

    record = session.get(f"{endpoint}/images/{fingerprint}{project_q}", verify=False, timeout=(_CONNECT_TIMEOUT, _METADATA_TIMEOUT))
    if record.status_code == 404:
        raise HTTPException(status_code=404, detail={"code": "image_not_found", "message": "No such image in this project."})
    if record.status_code >= 400:
        raise HTTPException(status_code=502, detail={"code": "cluster_refused", "message": "The cluster refused to describe this image."})
    meta = (record.json() or {}).get("metadata") or {}
    size = meta.get("size")
    if isinstance(size, int) and size > settings.image_export_max_bytes:
        raise HTTPException(
            status_code=413,
            detail={"code": "image_too_large", "message": f"This image is larger than the export ceiling of {settings.image_export_max_bytes} bytes."},
        )

    upstream = session.get(
        f"{endpoint}/images/{fingerprint}/export{project_q}",
        verify=False, stream=True, timeout=(_CONNECT_TIMEOUT, settings.image_export_read_timeout_seconds),
    )
    if upstream.status_code >= 400:
        status = upstream.status_code
        upstream.close()
        if status == 404:
            raise HTTPException(status_code=404, detail={"code": "image_not_found", "message": "No such image in this project."})
        raise HTTPException(status_code=502, detail={"code": "cluster_refused", "message": "The cluster refused to export this image."})
    if upstream.headers.get("Content-Type", "").lower().startswith("multipart/"):
        upstream.close()
        raise HTTPException(
            status_code=409,
            detail={"code": "split_image", "message": "This image is stored as two files and cannot be exported as one."},
        )
    return upstream, meta


def _export_headers(fingerprint: str, upstream: Any, meta: Dict[str, Any]) -> Dict[str, str]:
    headers = {**_NO_STORE, "X-Image-Fingerprint": fingerprint}
    length = upstream.headers.get("Content-Length")
    if length and length.isdigit():
        headers["Content-Length"] = length
    image_type = meta.get("type")
    if image_type in ("container", "virtual-machine"):
        headers["X-Image-Type"] = image_type
    architecture = meta.get("architecture")
    if isinstance(architecture, str) and re.fullmatch(r"[a-z0-9_]{1,32}", architecture):
        headers["X-Image-Architecture"] = architecture
    return headers


async def _relay(upstream: Any, finish: Any) -> AsyncIterator[bytes]:
    """Hand the cluster's bytes on as they arrive; release the slot and audit however it ends.

    A failure after the first byte cannot change the status any more: the body simply ends short,
    which the caller sees against Content-Length and the fingerprint.
    """
    sent = 0
    error: Optional[str] = None
    chunks = upstream.iter_content(CHUNK_BYTES)
    try:
        while True:
            chunk = await asyncio.to_thread(next, chunks, None)
            if chunk is None:
                break
            if chunk:
                sent += len(chunk)
                yield chunk
    except asyncio.CancelledError:
        error = "the caller went away"
        raise
    except Exception as exc:  # noqa: BLE001 - recorded, then the body ends short
        error = f"the cluster stream failed ({type(exc).__name__})"
        logger.warning("Image export stream failed after %d bytes: %s", sent, exc)
        raise
    finally:
        await asyncio.to_thread(upstream.close)
        finish(sent, error)


@router.get(
    "/image-exports/{fingerprint}",
    summary="Download one private image from a cluster",
    description=(
        "Streams a unified image from the cluster's image store as application/octet-stream. The "
        "SHA-256 of the body equals the fingerprint. Requires the `image.export` capability and "
        "`write` on the cluster for the project. Answers 503 `busy` while this server already "
        "streams its share of exports; retry after Retry-After."
    ),
    response_class=StreamingResponse,
    responses={
        200: {"content": {"application/octet-stream": {}}, "description": "The image file"},
        409: {"description": "`split_image`: stored as two files, cannot stream as one"},
        413: {"description": "`image_too_large`: larger than the export ceiling"},
    },
)
async def export_image(
    fingerprint: str,
    request: Request,
    cluster_id: str = Query(..., min_length=1, max_length=253, description="Registered Cluster identifier"),
    project: str = Query("default", pattern=LXD_NAME_PATTERN, description="LXD project that holds the image"),
    api_key: Dict[str, Any] = Depends(require_explicit_capability("image.export", on_refusal=_audit_refused_capability)),
):
    global _active
    if not _FINGERPRINT.fullmatch(fingerprint):
        raise HTTPException(status_code=422, detail="Invalid image fingerprint")
    org_id, org_slug = await key_console_gate.cluster_org(cluster_id)

    def audit(result: str, error: Optional[str] = None, **details: Any) -> None:
        _audit_key_action(
            api_key, action=AUDIT_EXPORT, target_id=fingerprint, cluster_id=cluster_id, project=project,
            result=result, details=details or None, error_message=error,
            target_organization_id=org_id, target_organization_slug=org_slug,
        )

    try:
        await assert_may_export(api_key, cluster_id, project)
        _spend_start(str(api_key.get("id") or ""))
    except HTTPException as refusal:
        if refusal.status_code < 500:
            audit("failure", str(refusal.detail)[:500])
        raise

    if _active >= get_settings().image_export_max_active_per_worker:
        raise HTTPException(
            status_code=503,
            detail={"code": "busy", "message": "Too many image exports are running. Try again shortly."},
            headers={"Retry-After": str(BUSY_RETRY_SECONDS)},
        )
    _active += 1
    released = False

    def release() -> None:
        global _active
        nonlocal released
        if not released:
            released = True
            _active -= 1

    try:
        upstream, meta = await asyncio.to_thread(_open_export, cluster_id, project, fingerprint)
    except HTTPException as refusal:
        release()
        audit("failure", str(refusal.detail)[:500])
        raise
    except Exception as exc:  # noqa: BLE001 - a dead cluster is a 503, never a traceback
        release()
        logger.warning("Image export could not start on %s: %s", cluster_id, exc)
        audit("failure", f"the cluster did not answer ({type(exc).__name__})")
        raise HTTPException(
            status_code=503, detail={"code": "cluster_unreachable", "message": "The cluster did not answer."},
        ) from exc

    def finish(sent: int, error: Optional[str]) -> None:
        release()
        audit("failure" if error else "success", error, bytes=sent, size=meta.get("size"), type=meta.get("type"))

    return StreamingResponse(
        _relay(upstream, finish),
        media_type="application/octet-stream",
        headers=_export_headers(fingerprint, upstream, meta),
    )
