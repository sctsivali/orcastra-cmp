"""How a stored journal line reads, applied each time it is served.

Lines keep the text they were written with, so the wording and the redaction are applied on read
and an old line reads like a new one.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from app.core.error_sanitizer import cluster_error_text
from app.services.task_journal.vocabulary import ACTION_DESCRIPTIONS, humanise_action

_MESSAGE_LIMIT = 512

# Actions whose target is a request path or a secret's path, which names nothing a reader can use.
_WITHOUT_SUBJECT = ("rbac.access_denied", "vault.")

TENANT_TASK_ERROR = "This did not finish. Ask your provider for the cause."


def describe(action: str) -> str:
    return ACTION_DESCRIPTIONS.get(action) or humanise_action(action)


def names_its_subject(action: str) -> bool:
    return not action.startswith(_WITHOUT_SUBJECT)


def error_text(error: Any, *, tier: str) -> Optional[str]:
    """A task's error. A Tenant learns that it failed; LXD's text names pools, members and paths."""
    if error is None or str(error) == "":
        return None if error is None else ""
    if tier == "tenant":
        return TENANT_TASK_ERROR
    return cluster_error_text(error, limit=_MESSAGE_LIMIT)


def is_provider_text(row: Mapping[str, Any]) -> bool:
    """Whether the stored message may hold text a Tenant does not get.

    An audit line of a failure ends in the error, and an LXD warning is LXD's text throughout.
    `task_scope.log_text_match` is the SQL form of this rule.
    """
    return row.get("kind") not in ("audit", "lifecycle") or row.get("result") == "failure"


def message_text(row: Mapping[str, Any], *, stored: Optional[str], tier: str) -> str:
    """The log line `tier` reads for `row`, whose stored text is `stored`."""
    stored = str(stored or "")
    action = str(row.get("action") or "")
    if row.get("kind") == "audit":
        if tier == "tenant" and is_provider_text(row):
            subject = str(row.get("resource_name") or "") if names_its_subject(action) else ""
            return f"{describe(action)} {subject}".strip() + ": did not finish"
        if not names_its_subject(action):
            stored = describe(action) + (": denied" if row.get("result") == "denied" else "")
        else:
            former = humanise_action(action)
            if stored.startswith(former):
                stored = describe(action) + stored[len(former):]
    elif tier == "tenant" and is_provider_text(row):
        return "The cluster reported a warning. Ask your provider for the cause."
    return cluster_error_text(stored, limit=_MESSAGE_LIMIT)
