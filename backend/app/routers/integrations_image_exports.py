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

Exports are bounded several ways: a per-key hourly start budget and a per-key share of concurrent
exports, both shared by every worker through Redis (both fail closed, as a start hands out a whole
disk); a per-worker cap on concurrent streams (each holds a cluster connection for as long as the
download takes); a size ceiling, checked against the record and again against the bytes relayed;
a send timeout, so a caller that stops reading gives its slot back; and a key revoked mid-stream
stops its export at the next checkpoint. The caller checks the bytes it received against the
fingerprint: a unified image's fingerprint is the SHA-256 of its file.

A download that broke can be picked up with `Range: bytes=N-`, which answers 206 with the rest. A
range passes every gate a whole export does and spends a start of its own, so it opens nothing new.
A cluster that ignores the range answers 200 with the whole image, and the caller drops what it has.
"""

import asyncio
import contextvars
import logging
import re
import time
import uuid
from functools import partial
from typing import Any, AsyncIterator, Dict, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.core.api_key_capabilities import project_grant_is_unrestricted
from app.core.api_key_permissions import assert_cluster_permission
from app.core.config import get_settings
from app.core.lxd_names import LXD_NAME_PATTERN
from app.middleware.security import _shared_allow
from app.middleware.stream_cut import DeliberateStop, mark_cut, send_stalled, set_send_deadline
from app.routers.image_uploads import _image_store_project
from app.routers import integrations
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
# How often a running export reads its key again and renews its share of the key's exports.
CHECKPOINT_SECONDS = 30
_CONNECT_TIMEOUT = 5
_METADATA_TIMEOUT = 60
_FINGERPRINT = re.compile(r"^[a-f0-9]{64}$")
# One open-ended range: what a broken download needs. 15 digits is far past any disk.
_RANGE = re.compile(r"^bytes=(\d{1,15})-$")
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
    # A view-only `default` refuses anything that reaches inside a guest. A project without
    # features.images reads `default`'s image store, where other parties publish too, so where the
    # image is read from counts, as it does for an upload.
    await refuse_key_default_operation(
        api_key, cluster_id, [project], lands_in=lambda: _image_store_project(cluster_id, project),
    )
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


# One key's share of concurrent exports, as a sorted set of lease ids scored by their expiry, so a
# worker that dies holding one stops counting once _lease_seconds() pass.
_TAKE_LEASE = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 0 end
redis.call('ZADD', KEYS[1], ARGV[3], ARGV[4])
redis.call('EXPIRE', KEYS[1], ARGV[5])
return 1
"""


class _Stop(DeliberateStop):
    """Ends a running export on purpose; its message is the audited reason."""


def _lease_bucket(key_id: str) -> str:
    return f"orcastra:image-export:active:{key_id}"


def _redis() -> Any:
    from app.core.cache import get_cache_manager

    return get_cache_manager().redis_client


def _lease_seconds() -> int:
    """How long a share outlives its last renewal: longer than any wait inside a running export
    (a checkpoint, a chunk the caller is slow to take, a silent cluster), so a live export never
    loses it, and a worker that died stops counting soon after."""
    s = get_settings()
    return CHECKPOINT_SECONDS + s.image_export_send_timeout_seconds + s.image_export_read_timeout_seconds + 60


def _take_lease(key_id: str, lease_id: str) -> Optional[bool]:
    """One of the key's export shares. None when the store cannot answer."""
    try:
        client = _redis()
        if client is None:
            return None
        now = time.time()
        taken = client.register_script(_TAKE_LEASE)(
            keys=[_lease_bucket(key_id)],
            args=[now, get_settings().image_export_max_active_per_key, now + _lease_seconds(), lease_id, 2 * _lease_seconds()],
        )
        return bool(int(taken))
    except Exception as exc:  # noqa: BLE001 - not knowing is a refusal here, never a pass
        logger.warning("Image export share store unavailable: %s", type(exc).__name__)
        return None


def _renew_lease(key_id: str, lease_id: str) -> bool:
    """False when the share is gone (it lapsed and another export may hold it). True when renewed,
    or when the store cannot answer: an outage must not cut a running export."""
    try:
        client = _redis()
        if client is None:
            return True
        renewed = client.zadd(_lease_bucket(key_id), {lease_id: time.time() + _lease_seconds()}, xx=True, ch=True)
        client.expire(_lease_bucket(key_id), 2 * _lease_seconds())
        return bool(renewed)
    except Exception as exc:  # noqa: BLE001 - not knowing is not a reason to cut a backup halfway
        logger.warning("Could not renew an image export share: %s", type(exc).__name__)
        return True


def _key_now(key_id: str) -> Optional[Dict[str, Any]]:
    """The key's record as Vault holds it now, or None when it cannot be read. Blocking."""
    record = integrations._read_api_key_metadata_blocking(key_id)
    if not record:
        return None
    record = dict(record)
    record.setdefault("id", key_id)
    return record


async def _still_may_export(key_id: str, cluster_id: str, project: str) -> None:
    """Raise _Stop when the key, as it stands now, may no longer export from here.

    Read from the key's own record rather than the revocation tombstone: every edit of a key drops
    that tombstone, one that widens it too, and it lapses before a slow export's next checkpoint. A
    record or a check that cannot be read leaves a running export alone: a Vault or database blip
    must not cut a backup halfway, and every new export is checked in full.
    """
    record = await asyncio.to_thread(_key_now, key_id)
    if not record:
        return
    try:
        integrations.refuse_an_unusable_key(record)
    except HTTPException:
        raise _Stop("the key was revoked, turned off or expired") from None
    try:
        narrowed = await integrations.key_as_it_may_act_now(record)
        integrations.assert_explicit_capability(narrowed, CAPABILITY)
        grant = assert_cluster_permission(narrowed, cluster_id, REQUIRED_PERMISSION)
        projects = grant.get("projects", ["default"]) or []
        if not project_grant_is_unrestricted(projects) and project not in projects:
            raise HTTPException(status_code=403, detail=f"No permission for project {project}")
    except HTTPException as refusal:
        if refusal.status_code >= 500:
            return
        raise _Stop("the key may no longer export from this cluster or project") from None
    except Exception as exc:  # noqa: BLE001 - see above: unknown is not a refusal mid-stream
        logger.warning("Could not re-check an exporting key: %s", type(exc).__name__)


def _drop_lease(key_id: str, lease_id: str) -> None:
    try:
        client = _redis()
        if client is not None:
            client.zrem(_lease_bucket(key_id), lease_id)
    except Exception as exc:  # noqa: BLE001 - it lapses within _lease_seconds()
        logger.warning("Could not give back an image export share: %s", type(exc).__name__)


def _cluster_session(cluster_id: str) -> Tuple[str, Any]:
    """The cluster's API endpoint and its authenticated HTTP session. Blocking: run in a thread.

    Reconnects when the pool holds no client, as the other cluster routes do: after a restart while
    Vault was sealed the pool stays empty until something reconnects, and a healthy cluster must not
    answer 503 to an export in the meantime.
    """
    client = get_lxd_service().get_client_with_reconnect(cluster_id)
    if client is None:
        raise HTTPException(status_code=503, detail={"code": "cluster_unreachable", "message": "The cluster did not answer."})
    return client.api._api_endpoint, client.api.session


def _range_start(request: Request) -> int:
    """Where the caller wants the image from: 0 for the whole of it."""
    asked = request.headers.get("range")
    if asked is None:
        return 0
    match = _RANGE.fullmatch(asked.strip())
    if not match:
        raise HTTPException(
            status_code=416,
            detail={"code": "range_not_supported", "message": "Only one open-ended range is supported, for example bytes=1048576-."},
        )
    return int(match.group(1))


def _open_export(cluster_id: str, project: str, fingerprint: str, start: int = 0) -> Tuple[Any, Dict[str, Any]]:
    """Read the image's record, then open its export as a stream from byte `start`. Blocking: run in
    a thread. The stream's status is 206 when it starts there, 200 when it is the whole image.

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

    past_end = HTTPException(
        status_code=416, detail={"code": "range_past_end", "message": "The image ends before this range."},
        headers={"Content-Range": f"bytes */{size}"} if isinstance(size, int) else None,
    )
    if isinstance(size, int) and start >= size > 0:
        raise past_end
    upstream = session.get(
        f"{endpoint}/images/{fingerprint}/export{project_q}",
        verify=False, stream=True, timeout=(_CONNECT_TIMEOUT, settings.image_export_read_timeout_seconds),
        **({"headers": {"Range": f"bytes={start}-"}} if start else {}),
    )
    if upstream.status_code == 416:
        upstream.close()
        raise past_end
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
    # important: the caller joins these bytes to the ones it has, so a 206 must start where it asked.
    if upstream.status_code == 206 and not re.fullmatch(rf"bytes {start}-\d+/\d+", upstream.headers.get("Content-Range", "")):
        upstream.close()
        raise HTTPException(status_code=502, detail={"code": "cluster_refused", "message": "The cluster answered with another part of this image."})
    return upstream, meta


def _export_headers(fingerprint: str, upstream: Any, meta: Dict[str, Any]) -> Dict[str, str]:
    headers = {**_NO_STORE, "X-Image-Fingerprint": fingerprint, "Accept-Ranges": "bytes"}
    if upstream.status_code == 206:
        headers["Content-Range"] = upstream.headers["Content-Range"]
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


async def _relay(upstream: Any, progress: Dict[str, Any], checkpoint: Any) -> AsyncIterator[bytes]:
    """Hand the cluster's bytes on as they arrive, counting them. Ending the export, and deciding
    whether the caller received all of it, is _ExportResponse's job.

    `checkpoint` is awaited every CHECKPOINT_SECONDS and raises _Stop to end the export.
    A failure after the first byte cannot change the status any more: the body simply ends short,
    which the caller sees against Content-Length and the fingerprint.
    """
    ceiling = get_settings().image_export_max_bytes
    chunks = upstream.iter_content(CHUNK_BYTES)
    checked = time.monotonic()
    try:
        while True:
            chunk = await asyncio.to_thread(next, chunks, None)
            if chunk is None:
                return
            if not chunk:
                continue
            progress["sent"] += len(chunk)
            if progress["sent"] > ceiling:
                # The record's size is the cluster's word; the bytes are what leaves.
                raise _Stop("the image grew past the export ceiling")
            if time.monotonic() - checked >= CHECKPOINT_SECONDS:
                checked = time.monotonic()
                await checkpoint()
            yield chunk
    except _Stop as stop:
        progress["error"] = str(stop)
        raise
    except Exception as exc:  # noqa: BLE001 - recorded, then the body ends short
        progress["error"] = f"the cluster stream failed ({type(exc).__name__})"
        logger.warning("Image export stream failed after %d bytes: %s", progress["sent"], exc)
        raise


def _close_quietly(upstream: Any) -> None:
    try:
        upstream.close()
    except Exception as exc:  # noqa: BLE001 - the export is over either way
        logger.debug("Closing an image export stream failed: %s", exc)


class _ExportResponse(StreamingResponse):
    """Ends the export (slot, audit, cluster stream) when the response ends, however it ends.

    important: not in the relay's finally. A caller that goes away cancels the relay through an
    anyio scope that keeps cancelling every later await, and a relay abandoned after a failed send
    is finalised only when it is collected, so code after an await there may run late or never: the
    slot would stay taken and a cut download could be audited as a success. This runs without
    awaiting anything, as soon as the response unwinds.

    The export counts as complete only once the closing message has reached the server, not when
    the cluster's stream ends with megabytes still on their way. The send deadline is applied by
    StreamCutMiddleware, the outermost layer, so a stalled caller unwinds the whole stack.
    """

    def __init__(self, content: Any, *, on_end: Any, progress: Dict[str, Any], **kwargs: Any) -> None:
        super().__init__(content, **kwargs)
        self._on_end = on_end
        self._progress = progress

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        set_send_deadline(scope, get_settings().image_export_send_timeout_seconds)

        async def tracked_send(message: Any) -> None:
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body", False):
                self._progress["completed"] = True

        try:
            await super().__call__(scope, receive, tracked_send)
        finally:
            if not self._progress["completed"]:
                # Without a Content-Length from the cluster, a cut body must not end cleanly.
                mark_cut(scope)
            if send_stalled(scope) and not self._progress["error"]:
                self._progress["error"] = "the caller stopped reading"
            self._on_end()


@router.get(
    "/image-exports/{fingerprint}",
    summary="Download one private image from a cluster",
    description=(
        "Streams a unified image from the cluster's image store as application/octet-stream. The "
        "SHA-256 of the body equals the fingerprint. `Range: bytes=N-` answers 206 with the rest from "
        "byte N, or 200 with the whole image when the cluster cannot start part-way. Requires the `image.export` capability and "
        "`write` on the cluster for the project. Answers 503 `busy` while this server already "
        "streams its share of exports, and 429 `key_busy` while this key already holds its share; "
        "retry after Retry-After. A caller that stops reading, or a key that may no longer export, "
        "ends the stream short."
    ),
    response_class=StreamingResponse,
    responses={
        200: {"content": {"application/octet-stream": {}}, "description": "The image file"},
        206: {"content": {"application/octet-stream": {}}, "description": "The rest of the image file"},
        416: {"description": "`range_not_supported` or `range_past_end`"},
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
    start = _range_start(request)
    org_id, org_slug = await key_console_gate.cluster_org(cluster_id)

    def audit(result: str, error: Optional[str] = None, **details: Any) -> None:
        _audit_key_action(
            api_key, action=AUDIT_EXPORT, target_id=fingerprint, cluster_id=cluster_id, project=project,
            result=result, details=details or None, error_message=error,
            target_organization_id=org_id, target_organization_slug=org_slug,
        )

    try:
        await assert_may_export(api_key, cluster_id, project)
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
    # important: taken before the first await below, so two requests on this worker cannot both
    # pass the cap while one waits on Redis.
    _active += 1
    key_id = str(api_key.get("id") or "")
    lease_id = uuid.uuid4().hex
    held = {"slot": True, "lease": False}

    def release() -> None:
        global _active
        if held["slot"]:
            held["slot"] = False
            _active -= 1
        if held["lease"]:
            held["lease"] = False
            _drop_lease(key_id, lease_id)

    try:
        leased = await asyncio.to_thread(_take_lease, key_id, lease_id)
        if leased is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "budget_unavailable", "message": "Image exports are paused for a moment. Try again shortly."},
                headers={"Retry-After": "60"},
            )
        if not leased:
            raise HTTPException(
                status_code=429,
                detail={"code": "key_busy", "message": "This key is already exporting as many images as it may at once."},
                headers={"Retry-After": str(BUSY_RETRY_SECONDS)},
            )
        held["lease"] = True
        # A start is spent only once the key may start, so a retry refused as key_busy costs nothing.
        _spend_start(key_id)
    except HTTPException as refusal:
        release()
        if refusal.status_code < 500:
            audit("failure", str(refusal.detail)[:500])
        raise
    except BaseException:
        release()
        raise

    async def checkpoint() -> None:
        await _still_may_export(key_id, cluster_id, project)
        if not await asyncio.to_thread(_renew_lease, key_id, lease_id):
            raise _Stop("the export lost its place in the key's share")

    try:
        upstream, meta = await asyncio.to_thread(_open_export, cluster_id, project, fingerprint, start)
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

    progress: Dict[str, Any] = {"sent": 0, "completed": False, "error": None}

    def end() -> None:
        release()
        error = progress["error"] or (None if progress["completed"] else "the caller went away")
        audit(
            "failure" if error else "success", error, bytes=progress["sent"], size=meta.get("size"), type=meta.get("type"),
            **({"start": start} if upstream.status_code == 206 else {}),
        )
        # Closing can block on the socket a relay thread may still be reading; never awaited here.
        asyncio.get_running_loop().run_in_executor(None, partial(contextvars.copy_context().run, _close_quietly, upstream))

    return _ExportResponse(
        _relay(upstream, progress, checkpoint),
        on_end=end,
        progress=progress,
        status_code=upstream.status_code,
        media_type="application/octet-stream",
        headers=_export_headers(fingerprint, upstream, meta),
    )
