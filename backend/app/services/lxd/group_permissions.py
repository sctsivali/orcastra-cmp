"""Replace the permissions of an LXD authorization group. Blocking: run it in a worker.

LXD replaces the whole permissions array on write and may persist only one of several permissions
sent together, so they are cleared and then added one at a time (read, merge, PUT, verify), with a
pause for LXD to persist each. Project and server permissions go first: LXD validates a nested
permission only once its project permission exists.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from pylxd.exceptions import LXDAPIException

from app.core.lxd_path import safe_segment

logger = logging.getLogger(__name__)

TIMEOUT = (5, 30)
VERIFY_ATTEMPTS = 3
SETTLE_SECONDS = 0.5
BEFORE_READ_SECONDS = 0.3
_FIRST = ("project", "server")

Permission = Dict[str, Any]


def _same(one: Permission, other: Permission) -> bool:
    return all(one.get(field) == other.get(field) for field in ("entity_type", "url", "entitlement"))


def _read(node: Any) -> Dict[str, Any]:
    """What a PUT must carry: LXD replaces the description along with the permissions."""
    metadata = node.get(timeout=TIMEOUT).json().get("metadata") or {}
    return {
        "description": metadata.get("description") or "",
        "permissions": list(metadata.get("permissions") or []),
    }


def _holds(group: Dict[str, Any], permission: Permission) -> bool:
    return any(_same(permission, held) for held in group["permissions"])


def set_description(client: Any, group_name: str, description: str) -> None:
    """Change only the description. PUT, because LXD may ignore a PATCH that sets an empty string."""
    node = client.api.auth.groups[safe_segment(group_name)]
    node.put(json={**_read(node), "description": description}, timeout=TIMEOUT)


class GroupPartlyApplied(Exception):
    """The change broke off after the group was emptied; `__cause__` says why."""


def replace_permissions(
    client: Any, group_name: str, permissions: List[Permission], description: Optional[str]
) -> List[Permission]:
    """Leave the group with exactly `permissions`; returns the ones LXD refused or did not keep.

    A refusal of the first step leaves the group as it was. Anything that breaks off after it
    raises GroupPartlyApplied: the group then holds only the permissions added so far.
    """
    node = client.api.auth.groups[safe_segment(group_name)]
    ordered = [p for p in permissions if p.get("entity_type") in _FIRST]
    ordered += [p for p in permissions if p.get("entity_type") not in _FIRST]

    cleared: Dict[str, Any] = {"permissions": []}
    if description is not None:
        cleared["description"] = description
    try:
        node.patch(json=cleared, timeout=TIMEOUT)
    except LXDAPIException:
        raise
    except Exception as failure:
        # No answer: the group may have been emptied.
        raise GroupPartlyApplied from failure
    time.sleep(SETTLE_SECONDS)

    try:
        not_saved = [permission for permission in ordered if not _add(node, group_name, permission)]
    except Exception as failure:
        raise GroupPartlyApplied from failure
    logger.info(
        "Group %s holds %d of %d permissions", group_name, len(ordered) - len(not_saved), len(ordered)
    )
    return not_saved


def _add(node: Any, group_name: str, permission: Permission) -> bool:
    time.sleep(BEFORE_READ_SECONDS)
    group = _read(node)
    if _holds(group, permission):
        return True
    for _attempt in range(VERIFY_ATTEMPTS):
        try:
            node.put(json={**group, "permissions": [*group["permissions"], permission]}, timeout=TIMEOUT)
        except LXDAPIException as refusal:
            logger.warning("LXD refused a permission of group %s: %s", group_name, refusal)
            return False
        time.sleep(SETTLE_SECONDS)
        group = _read(node)
        if _holds(group, permission):
            return True
    logger.warning("LXD did not keep a permission of group %s after %d attempts", group_name, VERIFY_ATTEMPTS)
    return False
