"""Tell OrcaHub that a partner let someone into an organization it manages, and read its answer.

OrcaHub writes the member; this side only asks. important: a 200 is not success. A receiver that is
switched off and a bare replay both answer 200 with nothing done, so only an explicit outcome counts and
anything else is sent again with the same event id. Even `added` only starts the wait: the member row of
the roster push is what completes the request (sweeper.py).
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence

from app.core.safe_http import SafeHTTPError
from app.services.cluster_access.common import now
from app.services.orcahub_sync import orcahub_credentials_in_turn
from app.services.orcahub_webhook import _post_signed

logger = logging.getLogger(__name__)

EVENT_TYPE = "cluster.access_approved"
ROLE = "PARTNER"
REFUSALS = frozenset({
    "organization_mismatch", "organization_unavailable", "approver_not_allowed", "approver_email_unverified",
    "requester_no_account", "requester_not_eligible", "invalid_role",
})
ROSTER_PUSHES = frozenset({"scheduled", "delayed", "off"})


@dataclass(frozen=True)
class Event:
    request_id: str
    round: int
    cluster_id: str
    organization: Any
    owner_keys: Sequence[str]
    requester_email: str
    approver_email: str

    def payload(self) -> Dict[str, Any]:
        external_id = self.organization.external_id
        name = f"orcastra-cluster-access:{self.request_id}:{external_id}:{self.round}"
        return {
            "eventId": str(uuid.uuid5(uuid.NAMESPACE_URL, name)),
            "eventType": EVENT_TYPE,
            "occurredAt": now().isoformat(),
            "orcastraClusterId": self.cluster_id,
            "organizationExternalId": external_id,
            "requestId": self.request_id,
            "requesterEmail": self.requester_email,
            "approverEmail": self.approver_email,
            "role": ROLE,
        }


@dataclass(frozen=True)
class Answer:
    """`state` is waiting (OrcaHub did its part), failed (it will not), or retry (nobody knows yet)."""

    state: str
    outcome: Optional[str] = None
    reason: Optional[str] = None
    roster_push: Optional[str] = None
    invitation_expires_at: Optional[datetime] = None


RETRY = Answer("retry")
# Every key OrcaHub would take is ended, has no address to call back, or could not be read just now.
NO_USABLE_KEY = Answer("retry", reason="no_usable_key")


def _moment(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_answer(head: bytes, requester_email: str) -> Answer:
    try:
        body = json.loads(head)
    except ValueError:
        return RETRY
    if not isinstance(body, dict) or body.get("status") != "processed":
        return RETRY
    outcome = body.get("outcome")
    if outcome == "refused":
        reason = body.get("reason")
        # A reason this version does not know is shown as the general one, never as sent.
        known = reason if isinstance(reason, str) and reason in REFUSALS else "requester_not_eligible"
        return Answer("failed", outcome, known)
    if outcome not in ("added", "already_member", "invited"):
        return RETRY
    role, email = body.get("role"), body.get("memberEmail")
    if not isinstance(role, str) or not isinstance(email, str) or not email:
        return RETRY
    if role != ROLE:
        return Answer("failed", outcome, "lower_invitation" if outcome == "invited" else "lower_role")
    if email != requester_email:
        # Members are matched on the exact address, so a row under another spelling lets nobody in.
        return Answer("failed", outcome, "email_case")
    push = body.get("rosterPush")
    return Answer(
        "waiting", outcome,
        roster_push=push if isinstance(push, str) and push in ROSTER_PUSHES else None,
        invitation_expires_at=_moment(body.get("expiresAt")) if outcome == "invited" else None,
    )


async def send(event: Event) -> Answer:
    """Deliver the event once. Another owner key is tried only when this one is the wrong one."""
    payload = event.payload()
    refused: Optional[Answer] = None
    wrong_keys = 0
    async for creds in orcahub_credentials_in_turn(event.organization, event.owner_keys):
        try:
            answer = read_answer(await _post_signed(creds, payload), event.requester_email)
        except SafeHTTPError as exc:
            if exc.status_code == 400:
                return Answer("failed", reason="not_supported")
            if exc.status_code != 401:
                logger.info("Access request %s was not delivered: %s", event.request_id, exc)
                return RETRY
            answer = Answer("failed", reason="signature_refused")
        except Exception as exc:  # noqa: BLE001 - anything unexpected is sent again
            logger.warning("Access request %s was not delivered: %s", event.request_id, type(exc).__name__)
            return RETRY
        if answer.reason not in ("organization_mismatch", "signature_refused"):
            return answer
        refused = answer
        wrong_keys += 1
    # A key that could not be read may be the right one, so only a full round of refusals is an answer.
    owned = {event.organization.api_key_id, *filter(None, event.owner_keys)}
    return refused if refused is not None and wrong_keys == len(owned) else NO_USABLE_KEY
