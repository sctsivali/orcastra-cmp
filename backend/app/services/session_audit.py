"""
Session audit logger: connect and disconnect events of console, terminal and
desktop sessions, with duration and bandwidth, in the session audit table.

Writes run as background tasks with a short retry, so audit logging never
blocks the WebSocket proxy. An event that fails every retry is logged as lost.
"""

import logging
import asyncio
from typing import Any, Dict, Optional

from app.core.database import async_session_maker
from app.models.db_models import SessionAuditLog
from app.services.session_models import KeyActor

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
_RETRY_BACKOFF = 0.5  # seconds, doubles each retry


async def _write_audit_with_retry(entry_kwargs: dict) -> None:
    """Write a single audit log entry with exponential-backoff retry."""
    for attempt in range(_MAX_RETRIES):
        try:
            async with async_session_maker() as db:
                entry = SessionAuditLog(**entry_kwargs)
                db.add(entry)
                await db.commit()
                return
        except Exception:
            if attempt < _MAX_RETRIES - 1:
                wait = _RETRY_BACKOFF * (2 ** attempt)
                logger.warning(
                    "Audit log write attempt %d/%d failed, retrying in %.1fs",
                    attempt + 1, _MAX_RETRIES, wait, exc_info=True,
                )
                await asyncio.sleep(wait)
            else:
                logger.error(
                    "Audit log write FAILED after %d attempts, event lost",
                    _MAX_RETRIES, exc_info=True,
                )


def _actor_columns(user_id: str, user_email: str, key_actor: Optional[KeyActor]) -> Dict[str, Any]:
    """The actor columns of a row. A key's session names the key and its customer, and no person.

    important: user_id and user_email stay NULL for a key, as for an agent's desktop session: the
    table is what a tenant reads to see who reached their instances, and a made-up person there
    could not be told from a real one.
    """
    if key_actor is None:
        return {"user_id": user_id, "user_email": user_email}
    return {
        "user_id": None,
        "user_email": None,
        "api_key_id": key_actor.api_key_id,
        # The name it had then, so the record reads the same after a rename or a delete.
        "api_key_name": (key_actor.app_name or "")[:100] or None,
        "subject_external_id": key_actor.subject_external_id,
        "subject_email": key_actor.subject_email,
    }


async def log_session_connect(
    session_id: str,
    instance_name: str,
    host: str,
    project: str,
    protocol: str,
    user_id: str,
    user_email: str,
    user_role: str,
    target_organization_id: int | None = None,
    target_org_slug: str | None = None,
    break_glass_grant_id: int | None = None,
    key_actor: KeyActor | None = None,
) -> None:
    """Log a session connect event to the audit table."""
    await _write_audit_with_retry({
        "session_id": session_id,
        "event_type": "connect",
        "instance_name": instance_name,
        "host": host,
        "project": project,
        "protocol": protocol,
        **_actor_columns(user_id, user_email, key_actor),
        "user_role": user_role,
        "target_organization_id": target_organization_id,
        "target_org_slug": target_org_slug,
        "break_glass_grant_id": break_glass_grant_id,
    })
    logger.debug("Audit: session %s connected (%s@%s)", session_id, user_email, instance_name)


async def log_session_disconnect(
    session_id: str,
    instance_name: str,
    host: str,
    project: str,
    protocol: str,
    user_id: str,
    user_email: str,
    user_role: str,
    duration_seconds: int,
    download_bytes: int,
    upload_bytes: int,
    target_organization_id: int | None = None,
    target_org_slug: str | None = None,
    break_glass_grant_id: int | None = None,
    key_actor: KeyActor | None = None,
    end_reason: str | None = None,
) -> None:
    """Log a session disconnect event with metrics, and why it ended, to the audit table."""
    await _write_audit_with_retry({
        "session_id": session_id,
        "event_type": "disconnect",
        "instance_name": instance_name,
        "host": host,
        "project": project,
        "protocol": protocol,
        **_actor_columns(user_id, user_email, key_actor),
        "user_role": user_role,
        "duration_seconds": duration_seconds,
        "download_bytes": download_bytes,
        "upload_bytes": upload_bytes,
        "target_organization_id": target_organization_id,
        "target_org_slug": target_org_slug,
        "break_glass_grant_id": break_glass_grant_id,
        "end_reason": end_reason,
    })
    logger.debug(
        "Audit: session %s disconnected (%s, %ds, ↓%d ↑%d bytes)",
        session_id, user_email, duration_seconds, download_bytes, upload_bytes,
    )


# important: asyncio keeps only a weak reference to a running task. An
# unreferenced create_task() can be garbage collected before it runs, and the
# disconnect row (the one with duration and byte totals) is then silently never
# written. Hold a strong reference until the write finishes.
_pending: set = set()


def _schedule(coro, event: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("No event loop for audit log, skipping %s event", event)
        coro.close()
        return
    task = loop.create_task(coro)
    _pending.add(task)
    task.add_done_callback(_pending.discard)


def fire_and_forget_connect(**kwargs) -> None:
    """Schedule connect audit log as a background task (non-blocking)."""
    _schedule(log_session_connect(**kwargs), "connect")


def fire_and_forget_disconnect(**kwargs) -> None:
    """Schedule disconnect audit log as a background task (non-blocking)."""
    _schedule(log_session_disconnect(**kwargs), "disconnect")
