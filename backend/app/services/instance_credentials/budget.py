"""Rate limits for reading app credentials, on top of the key's general request budget.

Two buckets per key: one for the key as a whole, one per instance it reads, so polling one new
instance cannot spend the key's whole minute and a leaked key cannot sweep a fleet's secrets at the
general budget's pace.

important: these fail CLOSED, unlike the general limiter (`_shared_allow` explains why that one
fails open). A read hands out secrets; while the shared store cannot count, refusing for a minute
costs less than an unbounded sweep.
"""

from __future__ import annotations

import logging

from fastapi import HTTPException

from app.core.config import get_settings
from app.middleware.security import _shared_allow

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60
ADMIN_TESTS_PER_MINUTE = 20


def _spend(bucket: str, limit: int, what: str) -> None:
    allowed = _shared_allow(bucket, limit, WINDOW_SECONDS)
    if allowed is None:
        logger.warning("Refusing a credentials read (%s): the shared budget store cannot answer", what)
        raise HTTPException(
            status_code=503,
            detail={"code": "budget_unavailable", "message": "Credential reads are paused for a moment. Try again shortly."},
            headers={"Retry-After": str(WINDOW_SECONDS)},
        )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": f"Too many credential reads {what}. Try again in a minute."},
            headers={"Retry-After": str(WINDOW_SECONDS)},
        )


def spend_key_read(key_id: str, cluster_id: str, project: str, instance: str) -> None:
    settings = get_settings()
    _spend(f"instance-credentials:key:{key_id}", settings.integration_credentials_reads_per_key_per_minute, "for this key")
    _spend(
        f"instance-credentials:instance:{key_id}:{cluster_id}:{project}:{instance}",
        settings.integration_credentials_reads_per_instance_per_minute, "for this instance",
    )


def spend_admin_test(actor: str) -> None:
    _spend(f"instance-credentials:test:{actor}", ADMIN_TESTS_PER_MINUTE, "from this account")
