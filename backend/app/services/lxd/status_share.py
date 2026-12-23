"""The collector's cluster statuses, shared with a cluster list that has to be read again.

The collector's leader reads every cluster's status each cycle for the monitoring dashboard. A
visitor whose own list expired would otherwise repeat that read and wait for the slowest cluster.

A status says the same whoever asks: it is read by cluster id with the dashboard's certificate.
What a caller may see is decided by the reader, which takes only the clusters in its own scope.

important: only a status read before no known change is reused. A write moves the capacity
generation and a change on the cluster supersedes the family; either one retires the whole share.
"""

import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.cache import CAPACITY_GENERATION_KIND, SHARED_STATUS_KEY, get_resource_list_generation
from app.models.schemas import NodeStatus
from app.services.lxd import health

logger = logging.getLogger(__name__)

# Longer than one collector cycle (a sweep plus its 30 s pause).
SHARED_STATUS_MAX_AGE_SECONDS = 90


def generation(cache: Any) -> Optional[str]:
    """The token to read before the sweep starts and hand to `publish`."""
    return get_resource_list_generation(cache, CAPACITY_GENERATION_KIND)


def publish(cache: Any, statuses: Iterable[NodeStatus], *, started: float, before: Optional[str]) -> None:
    """Share the statuses of the clusters that answered, unless a change landed during the read."""
    if generation(cache) != before:
        return
    rows = {s.name: s.model_dump() for s in statuses if s.connected and s.resources is not None}
    if rows:
        cache.set(
            "api_responses", SHARED_STATUS_KEY,
            {"at": started, "generation": before, "statuses": rows},
            ttl=SHARED_STATUS_MAX_AGE_SECONDS,
        )
    else:
        # Nobody answered: the reading before this one must not go on saying they do.
        cache.delete("api_responses", SHARED_STATUS_KEY)


def take(cache: Any, names: List[str]) -> Tuple[Dict[str, NodeStatus], Optional[float]]:
    """The shared status of each named cluster, and when that read began. Empty when unusable."""
    body = cache.get("api_responses", SHARED_STATUS_KEY)
    if not isinstance(body, dict):
        return {}, None
    at = body.get("at")
    if not isinstance(at, (int, float)) or not 0 <= time.time() - at <= SHARED_STATUS_MAX_AGE_SECONDS:
        return {}, None
    marked_at = getattr(cache, "superseded_at", None)
    changed_at = marked_at(CAPACITY_GENERATION_KIND) if callable(marked_at) else None
    if body.get("generation") != generation(cache) or (isinstance(changed_at, float) and at <= changed_at):
        return {}, None
    rows = body.get("statuses") or {}
    failures = health.failure_times()

    def failed_since(name: str) -> bool:
        # The failure itself, not only the trip: a trip lapses before the reading does.
        return health.is_tripped(name) or failures.get(name, 0.0) >= at

    try:
        taken = {n: NodeStatus(**rows[n]) for n in names if n in rows and not failed_since(n)}
    except Exception as exc:  # noqa: BLE001 - an unreadable share costs a read, never the page
        logger.warning("Ignoring the shared cluster statuses: %s", exc)
        return {}, None
    return taken, (float(at) if taken else None)
