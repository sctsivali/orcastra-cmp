"""Journal rows on the wire, with the field policy of the caller's tier applied.

Every declared field of `TaskRecord` and `ClusterLogEntry` is set here explicitly, so a column
the models gain but this module does not set fails a test instead of reaching the frontend as a
silent default. The tier is an argument: this package never reads the request scope itself.

Field policy: `target_organization_id/slug` and `requestor.address` reach Admin only;
`location` reaches Admin and Partner; a tenant's `metadata` and `details` are cut to the
allowlist below, it gets no `requestor`, no other person's identity (core/person_names.py) and no
hypervisor error text. Every message and error is cleaned here as well as on write, because a
stored line keeps the text it was written with (wording.py). Nothing here can reveal what was
never stored (`fds`, exec command lines, audit before/after bodies).
"""

from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from app.core.person_names import hide_other_actor, hides_people
from app.services.task_journal.wording import error_text, message_text

TENANT_DETAIL_KEYS = frozenset(
    {"operation_id", "image", "instance_type", "profiles", "project", "automated", "schedule_id", "snapshot"}
)


def _mapping(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _optional_str(value: Any) -> Optional[str]:
    return None if value is None else str(value)


def _tenant_cut(details: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in details.items() if key in TENANT_DETAIL_KEYS}


def _requestor(value: Any, tier: str, *, hidden: bool) -> Optional[Dict[str, Optional[str]]]:
    source = _mapping(value)
    # The username is a certificate fingerprint or a person's address on the cluster.
    if not source or hidden:
        return None
    return {
        "username": _optional_str(source.get("username")),
        "protocol": _optional_str(source.get("protocol")),
        "address": _optional_str(source.get("address")) if tier == "admin" else None,
    }


def duration_ms(
    started_at: Optional[datetime],
    finished_at: Optional[datetime],
    now: Optional[datetime] = None,
) -> Optional[int]:
    """finished - started once finished, now - started while open, None when never started."""
    if started_at is None:
        return None
    end = finished_at or now or datetime.now(timezone.utc)
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0, int((end - started_at).total_seconds() * 1000))


def task_row(
    row: Mapping[str, Any], *, tier: str, caller_email: Optional[str], now: Optional[datetime] = None
) -> Dict[str, Any]:
    """One `task_journal` row as a `TaskRecord` dict for `tier`."""
    metadata = _mapping(row.get("metadata"))
    requestor = metadata.pop("requestor", None)
    location = metadata.pop("location", None)
    admin = tier == "admin"
    hidden = hides_people(row, tier=tier)
    started_at = row.get("started_at")
    finished_at = row.get("finished_at")
    record = {
        "id": str(row["id"]),
        "seq": int(row["seq"]),
        "kind": row["kind"],
        "cluster_id": row["cluster_id"],
        "project": row.get("project") or "default",
        "resource_type": _optional_str(row.get("resource_type")),
        "resource_name": _optional_str(row.get("resource_name")),
        "operation_id": _optional_str(row.get("operation_id")),
        "operation_class": _optional_str(row.get("operation_class")),
        "action": _optional_str(row.get("action")),
        "description": row.get("description") or "",
        "status": row["status"],
        "status_code": row.get("status_code"),
        "progress": _optional_str(row.get("progress")),
        "error": error_text(row.get("error"), tier=tier),
        "may_cancel": bool(row.get("may_cancel")),
        "actor_email": _optional_str(row.get("actor_email")),
        "actor_role": _optional_str(row.get("actor_role")),
        "actor_kind": row.get("actor_kind") or "system",
        "api_key_id": _optional_str(row.get("api_key_id")),
        "requestor": _requestor(requestor, tier, hidden=hidden),
        "source": row.get("source") or "events",
        "request_id": _optional_str(row.get("request_id")),
        "target_organization_id": row.get("target_organization_id") if admin else None,
        "target_organization_slug": _optional_str(row.get("target_organization_slug")) if admin else None,
        "location": _optional_str(location) if tier in ("admin", "partner") else None,
        "metadata": _tenant_cut(metadata) if hidden else metadata,
        "lxd_created_at": row.get("lxd_created_at"),
        "lxd_updated_at": row.get("lxd_updated_at"),
        "started_at": started_at,
        "finished_at": finished_at,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "duration_ms": duration_ms(started_at, finished_at, now),
        "queue_position": row.get("queue_position") if row["status"] == "pending" else None,
    }
    return hide_other_actor(record, tier=tier, caller_email=caller_email)


def log_row(row: Mapping[str, Any], *, tier: str, caller_email: Optional[str]) -> Dict[str, Any]:
    """One `cluster_log` row as a `ClusterLogEntry` dict for `tier`."""
    details = row.get("details")
    presented: Optional[Dict[str, Any]] = _mapping(details) if isinstance(details, Mapping) else None
    if presented is not None and hides_people(row, tier=tier):
        presented = _tenant_cut(presented)
    elif presented is not None and isinstance(presented.get("requestor"), Mapping):
        # A lifecycle event brings its requestor here, under the same rule as a task's.
        presented["requestor"] = _requestor(presented["requestor"], tier, hidden=False)
    record = {
        "id": int(row["id"]),
        "ts": row["ts"],
        "kind": row["kind"],
        "severity": row["severity"],
        "cluster_id": _optional_str(row.get("cluster_id")),
        "project": _optional_str(row.get("project")),
        "resource_type": _optional_str(row.get("resource_type")),
        "resource_name": _optional_str(row.get("resource_name")),
        "action": row["action"],
        "message": message_text(row, stored=row.get("message"), tier=tier),
        "actor_email": _optional_str(row.get("actor_email")),
        "actor_role": _optional_str(row.get("actor_role")),
        "actor_kind": row.get("actor_kind") or "system",
        "api_key_id": _optional_str(row.get("api_key_id")),
        "result": _optional_str(row.get("result")),
        "request_id": _optional_str(row.get("request_id")),
        "event_id": _optional_str(row.get("event_id")),
        "task_id": _optional_str(row.get("task_id")),
        "target_organization_id": row.get("target_organization_id") if tier == "admin" else None,
        "details": presented,
    }
    return hide_other_actor(record, tier=tier, caller_email=caller_email)
