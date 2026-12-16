"""Whether an integration key may still open a customer's console or terminal.

Run at every step of a console link (core/console_launch.py): the mint, the redeem, each socket
ticket, each socket's connect and its minute re-check. Later steps read the key by id, without its
secret, so nothing opened from a link outlives a change to the key: revoked, deactivated, expired,
its secret rotated, `console.open` withdrawn, its grant for the cluster or project gone or paused,
`default` view only for it, or its purchase past the paid term.

important: a console is an interactive session inside the guest (a root shell on a container),
so the grant must reach `write` on the cluster, as `POST .../exec` does through the raw proxy.
"""

import hashlib
import hmac
import logging
import threading
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

from app.core.api_key_capabilities import assert_explicit_capability
from app.core.api_key_permissions import assert_cluster_permission
from app.core.blocking import BlockingPoolFull, BlockingTimeout, run_blocking

logger = logging.getLogger(__name__)

CONSOLE_CAPABILITY = "console.open"
REQUIRED_PERMISSION = "write"
_MARKER_CONTEXT = b"orcastra:console-credential:v1\n"
KEY_STORE_UNAVAILABLE = "Authentication backend unavailable"
SECRET_ROTATED = "The key's secret was rotated after this console link was made"

_lock = threading.Lock()
# key id -> (read at, monotonic; metadata; credential marker)
_cache: Dict[str, Tuple[float, Dict[str, Any], str]] = {}


def credential_marker(secret_hash: str) -> str:
    """A name for the key secret behind `secret_hash`, safe to keep beside a session.

    Rotating the secret changes the stored hash and so the marker; a link or session minted with
    the replaced secret then fails its next check. The hash itself never leaves Vault.
    """
    return hashlib.sha256(_MARKER_CONTEXT + secret_hash.encode("utf-8")).hexdigest()[:32]


def marker_for_secret(secret: str) -> str:
    """The marker of the secret a caller presented (already verified by validate_api_key)."""
    from app.routers.integrations import api_key_secret_hash

    return credential_marker(api_key_secret_hash(secret))


def forget(key_id: str) -> None:
    """Drop this worker's copy of a key. evict_api_key_cache calls it with every eviction."""
    with _lock:
        _cache.pop(key_id, None)


def _read_blocking(key_id: str) -> Tuple[Dict[str, Any], str]:
    from app.routers.integrations import get_api_key_from_vault, get_vault_integrations_client

    # important: Vault itself, not the shared mirror, which a read from before a revoke can refill.
    metadata, secret_hash = get_api_key_from_vault(get_vault_integrations_client(), key_id, use_cache=False)
    return metadata, credential_marker(secret_hash) if secret_hash else ""


async def _key(key_id: str) -> Tuple[Dict[str, Any], str]:
    """The key's stored metadata and secret marker, cached per worker like the validation cache."""
    from app.routers.integrations import _is_revoked_elsewhere
    from app.services.lxd.proxy import API_KEY_CACHE_TTL, VALIDATE_KEY_TIMEOUT, auth_executor

    with _lock:
        entry = _cache.get(key_id)
    if entry is not None and time.monotonic() - entry[0] <= API_KEY_CACHE_TTL and not _is_revoked_elsewhere(key_id):
        return entry[1], entry[2]
    try:
        metadata, marker = await run_blocking(
            _read_blocking, key_id, timeout=VALIDATE_KEY_TIMEOUT,
            label=f"key_console_gate[{key_id}]", executor=auth_executor,
        )
    except (BlockingTimeout, BlockingPoolFull):
        raise HTTPException(status_code=503, detail=KEY_STORE_UNAVAILABLE) from None
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(status_code=401, detail="Invalid API key") from None
        raise
    if not isinstance(metadata, dict) or not metadata:
        raise HTTPException(status_code=401, detail="Invalid API key")
    with _lock:
        if len(_cache) > 10_000:
            _cache.clear()
        _cache[key_id] = (time.monotonic(), metadata, marker)
    return metadata, marker


async def assert_may_open_console(api_key: Dict[str, Any], cluster_id: str, project: str) -> None:
    """The grant half: `console.open`, `write` on the cluster, the project, and the cluster's state.

    `api_key` is the key as it may act now (validate_api_key, or key_as_it_may_act_now).
    """
    from app.services.integration_cluster_checks import refuse_a_cluster_not_registered
    from app.services.key_default_view_only import refuse_key_default_operation
    from app.services.key_paid_term import refuse_guest_reach_in_retention

    assert_explicit_capability(api_key, CONSOLE_CAPABILITY)
    grant = assert_cluster_permission(api_key, cluster_id, REQUIRED_PERMISSION)
    projects = grant.get("projects", ["default"]) or []
    if project not in projects and "*" not in projects:
        raise HTTPException(status_code=403, detail=f"No permission for project {project}")
    await refuse_a_cluster_not_registered(cluster_id)
    # A console opens a session inside the guest, which a view-only `default` refuses.
    await refuse_key_default_operation(api_key, cluster_id, [project])
    refuse_guest_reach_in_retention(api_key, cluster_id)


async def check_key_console(key_id: str, *, cluster_id: str, project: str, marker: str) -> Dict[str, Any]:
    """Refuse unless the key, read now, may still open this console. Returns the narrowed key.

    401 for a key that is gone, revoked, inactive, expired or rotated; 403 or 404 from the grant
    checks; 503 while Vault or the database cannot answer.
    """
    from app.routers.integrations import (
        key_as_it_may_act_now,
        refuse_a_suspended_install,
        refuse_an_unusable_key,
    )

    metadata, current = await _key(key_id)
    refuse_an_unusable_key(metadata)
    if not current or not hmac.compare_digest(current, marker):
        raise HTTPException(status_code=401, detail=SECRET_ROTATED)
    await refuse_a_suspended_install(metadata, key_id)
    narrowed = await key_as_it_may_act_now(metadata)
    await assert_may_open_console(narrowed, cluster_id, project)
    return narrowed


async def cluster_org(cluster_id: str) -> Tuple[Optional[int], Optional[str]]:
    """The organization a console's audit records name, or (None, None) when it cannot be read.

    Named so a tenant's own view of the audit shows a key reaching into its instances, as the
    person-opened console and terminal do. A failed read never fails the console.
    """
    from app.core.database import async_session_maker
    from app.core.org_scope import resolve_cluster_org

    try:
        async with async_session_maker() as db:
            return await resolve_cluster_org(cluster_id, db)
    except Exception as exc:  # noqa: BLE001 - attribution only
        logger.warning("Console link: could not resolve the organization of %s: %s", cluster_id, type(exc).__name__)
        return None, None
