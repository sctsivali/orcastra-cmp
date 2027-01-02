"""What a refused or failed cluster operation says to each role.

LXD's own sentence names pools, cluster members and host paths. Partner and Admin run the cluster
and read it redacted; a Tenant reads one of the sentences below, which say what it can act on.
The status and the machine codes of an answer are the same for every role.
"""

import re

from app.core.error_sanitizer import cluster_error_text
from app.core.task_scope import caller_tier

TENANT_REFUSAL = "The cluster could not do this. Ask your provider for the cause."

# LXD's wording is not a stable API: a phrase that is missed falls back to TENANT_REFUSAL.
_TENANT_REASONS = (
    (re.compile(r"busy running|is busy", re.IGNORECASE),
     "Another operation is still running on this instance. Try again when it finishes."),
    (re.compile(r"already running", re.IGNORECASE), "The instance is already running."),
    (re.compile(r"already stopped|is not running", re.IGNORECASE), "The instance is not running."),
    (re.compile(r"no space left|out of space|quota|disk is full", re.IGNORECASE),
     "There is not enough storage space. Ask your provider to add some."),
    (re.compile(r"timed? ?out|deadline exceeded", re.IGNORECASE), "The cluster did not finish this in time."),
)

TENANT_SENTENCES = frozenset({TENANT_REFUSAL, *(sentence for _shape, sentence in _TENANT_REASONS)})


def cluster_refusal_text(error: object, *, limit: int = 300) -> str:
    """The reason to put in an HTTP answer for the current caller."""
    if caller_tier() != "tenant":
        return cluster_error_text(error, limit=limit)
    text = str(error or "")
    return next((sentence for shape, sentence in _TENANT_REASONS if shape.search(text)), TENANT_REFUSAL)
