"""Bounds the audit rows of a Vault read that keeps failing.

Several loops read each cluster's record and retry within seconds, so an outage would write one
row per try and per cluster, and a sweep over keys whose documents are gone does the same with
404s. The first failure for a path is recorded, then one row an hour with how many were left out,
then one when the path can be read again.

important: only reads are collapsed. A write, and any read behind a request that changes
something, is always recorded: those rows are the trail of what a person or a key did.
"""

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.core.request_context import get_request_context

logger = logging.getLogger(__name__)

REPEAT_ROW_SECONDS = 3600.0
# A cause that comes back after another one is worth a row, unless they alternate this quickly.
CAUSE_ROW_SECONDS = 60.0
# Paths come from callers too (an API key id), so the memo is bounded.
MAX_TRACKED = 4096
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass
class _Run:
    """One reader failing on one path for one cause."""

    since: datetime
    row_at: float
    seen_at: float
    failures: int = 1
    left_out: int = 0


_lock = threading.Lock()
# (action, path) -> (reader, cause) -> run, so a success on the path ends every reader's run.
_runs: "OrderedDict[Tuple[str, str], Dict[Tuple[str, str], _Run]]" = OrderedDict()


def _reader() -> Optional[str]:
    """Who the read is for: "" for the dashboard itself or an API key still being checked (the row
    names neither), None when the read must always be recorded."""
    context = get_request_context()
    if context is None or context.method is None:
        return ""
    if context.method.upper() not in _READ_METHODS:
        return None
    return context.user_id or ""


def failed(action: str, path: str, cause: str) -> Optional[Dict[str, Any]]:
    """Extra details for this failure's row, or None when the row is left out."""
    reader = _reader()
    if reader is None:
        return {}
    now = time.monotonic()
    with _lock:
        runs = _runs.setdefault((action, path), {})
        _runs.move_to_end((action, path))
        run = runs.get((reader, cause))
        if run is None:
            runs[(reader, cause)] = _Run(since=datetime.now(timezone.utc), row_at=now, seen_at=now)
            _trim()
            return {}
        run.failures += 1
        others = (other.seen_at for (who, _cause), other in runs.items() if who == reader and other is not run)
        came_back = any(at > run.seen_at for at in others)
        run.seen_at = now
        if now - run.row_at < (CAUSE_ROW_SECONDS if came_back else REPEAT_ROW_SECONDS):
            run.left_out += 1
            return None
        details = {"failures": run.failures, "left_out": run.left_out, "failing_since": run.since.isoformat()}
        run.row_at, run.left_out = now, 0
        return details


def recovered(action: str, path: str) -> Dict[str, Any]:
    """Extra details for a successful read's row: empty unless the path had been failing."""
    # The common case pays one dictionary lookup and no lock.
    if (action, path) not in _runs:
        return {}
    with _lock:
        runs = _runs.pop((action, path), None)
    if not runs:
        return {}
    return {
        "recovered": True,
        "failures": sum(run.failures for run in runs.values()),
        "failing_since": min(run.since for run in runs.values()).isoformat(),
    }


def stopping() -> List[Tuple[str, str, str, Dict[str, Any]]]:
    """(action, path, cause, details) for every failure left out so far. The next process starts
    without this memory, so these are written before the dashboard stops. Most paths are read again
    within seconds, so one not seen for an hour had stopped failing, or being read, before that."""
    now, today = time.monotonic(), datetime.now(timezone.utc)
    with _lock:
        runs = [(action, path, cause, run) for (action, path), found in _runs.items() for (_who, cause), run in found.items()]
        _runs.clear()
    return [
        (action, path, cause, {
            "failures": run.failures, "left_out": run.left_out, "failing_since": run.since.isoformat(),
            "last_failure": (today - timedelta(seconds=now - run.seen_at)).isoformat(),
            "dashboard_stopped": now - run.seen_at < REPEAT_ROW_SECONDS,
        })
        for action, path, cause, run in runs if run.left_out
    ]


def _trim() -> None:
    while len(_runs) > MAX_TRACKED:
        (action, path), runs = _runs.popitem(last=False)
        left_out = sum(run.left_out for run in runs.values())
        if left_out:
            logger.warning("%s on %s failed %d more times than its audit rows show", action, path, left_out)


def reset() -> None:
    with _lock:
        _runs.clear()
