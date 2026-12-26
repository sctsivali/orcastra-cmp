"""Push member changes from Orcastra back to OrcaHub.

Calls go to OrcaHub's external API, authenticated with the organization's API key credentials.
"""

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_key_expiry import classify_key
from app.core.safe_http import SafeHTTPError
from app.services.orcahub_callbacks import post_to_app
from app.models.db_models import Organization
from app.services.integration_callback_url import bound_callback_url
from app.services.organization_owners import owner_key_ids, owners_of

logger = logging.getLogger(__name__)

# How long a callback waits for the Vault reads behind its credentials. The Vault client has its
# own per-call timeouts and retries; this bounds the whole lookup per key.
CREDENTIAL_READ_SECONDS = 15.0

_ROLE_TO_ORCAHUB = {
    "admin": "partner",    # an admin managing the org is pushed as a partner
    "partner": "partner",
    "tenant": "tenant",
}


async def _get_orcahub_credentials(org: Organization, owner_keys: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    """OrcaHub callback URL and API key credentials for an org, or None.

    The org must have source='orcahub' and a stored api_key_id; the result holds app_url,
    api_key_id and api_key_secret. The primary owner key is tried first. When it cannot call back
    (ended, or no URL stored with its current secret), the other keys of the owner set
    (`owner_keys`, oldest first) are tried in turn, so an organization another owner still serves
    keeps its callbacks. Nothing is written.
    """
    async for creds in orcahub_credentials_in_turn(org, owner_keys):
        return creds
    return None


async def orcahub_credentials_in_turn(
    org: Organization, owner_keys: Sequence[str] = ()
) -> AsyncIterator[Dict[str, Any]]:
    """Every owner key that can call back, primary first, each read only when the caller asks for it."""
    if org.source != "orcahub" or not org.api_key_id:
        return
    org_id = org.id
    for key_id in [org.api_key_id, *[k for k in owner_keys if k and k != org.api_key_id]]:
        # important: the reads are blocking Vault calls; on the event loop a slow Vault would stall
        # every request this worker serves while a webhook or member push waited.
        try:
            creds = await asyncio.wait_for(
                asyncio.to_thread(_credentials_of, org_id, key_id), timeout=CREDENTIAL_READ_SECONDS
            )
        except asyncio.TimeoutError:
            logger.warning("OrcaHub credentials for org %s timed out on key %s", org_id, key_id)
            creds = None
        if creds:
            yield creds


def _credentials_of(org_id: int, key_id: str) -> Optional[Dict[str, Any]]:
    try:
        from app.routers.integrations import (
            get_vault_integrations_client,
            VAULT_INTEGRATIONS_PATH,
        )

        vault_client = get_vault_integrations_client()
        metadata = vault_client.vault_read(
            f"secret/data/{VAULT_INTEGRATIONS_PATH}/api_keys/{key_id}/metadata"
        )
        # important: a revoked, inactive or expired key gets no callback. Its integration is
        # gone, and the raw secret a callback carries must not leave the process for it, so the
        # secret is not even read.
        if classify_key(metadata) != "active":
            logger.info(
                "OrcaHub callback skipped for api key %s: the key is revoked, inactive or expired",
                key_id,
            )
            return None
        secret_data = vault_client.vault_read(
            f"secret/data/{VAULT_INTEGRATIONS_PATH}/api_keys/{key_id}/secret"
        )
        # important: only a URL the key's current secret stored, so a URL planted with a secret that
        # a rotation replaced never receives the new one. See services/integration_callback_url.py.
        app_url = bound_callback_url(metadata, secret_data.get("hash"))
        raw_secret = secret_data.get("raw")

        if not app_url:
            logger.warning(f"No callback URL stored with the current secret of API key {key_id}")
            return None

        if not raw_secret:
            logger.warning(f"No raw secret stored for API key {key_id}, cannot call back OrcaHub")
            return None

        return {
            "app_url": app_url,
            "api_key_id": key_id,
            "api_key_secret": raw_secret,
        }
    except Exception as e:
        logger.warning(f"Failed to retrieve OrcaHub credentials for org {org_id}: {e}")
        return None


@dataclass(frozen=True)
class MemberPush:
    """What became of a member change sent to OrcaHub.

    `note` is one sentence for the person who made the change, or None when there is nothing to say.
    It never repeats what the app answered: the address it came from belongs to whoever holds the key.
    """

    delivered: bool
    note: Optional[str] = None


NOT_MANAGED = MemberPush(delivered=False)
NOT_DELIVERED = MemberPush(
    delivered=False, note="OrcaHub did not take this change. Make it in OrcaHub as well."
)

UNCONFIRMED = "OrcaHub did not confirm this change. Check this person in OrcaHub."

# What OrcaHub reports about people it left out, in the order a reader needs it.
_LEFT_OUT = (
    ("errors", "OrcaHub refused this change. Check this person in OrcaHub."),
    ("skippedBanned", "This organization blocks this person in OrcaHub, so they were not added there."),
    ("skippedRole", "OrcaHub did not apply this role. Partners are invited in OrcaHub."),
    ("skippedAdmins", "This person is a platform admin in OrcaHub, so nothing changed there."),
    ("skippedForeignDomain", "OrcaHub did not add this person. Invite them in OrcaHub."),
    ("skippedUnverified", "OrcaHub did not add this person. Invite them in OrcaHub."),
)


def _read_push(head: bytes, adding: bool) -> Tuple[Dict[str, Any], Optional[str]]:
    """The counts of an accepted push, and a note when OrcaHub left the person out or does not say."""
    try:
        body = json.loads(head) if head else {}
    except ValueError:
        body = {}
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return {}, UNCONFIRMED
    note = next((note for field, note in _LEFT_OUT if data.get(field)), None)
    # `synced` counts everyone in place afterwards, also those who already were.
    return data, note or (UNCONFIRMED if adding and not data.get("synced") else None)


async def _push_to(org: Organization, owner_keys: Sequence[str], members: List[Dict[str, Any]]) -> MemberPush:
    """Send one organization's member changes, with the first owner key OrcaHub accepts for it."""
    if org.source != "orcahub" or not org.api_key_id:
        return NOT_MANAGED
    if not org.external_id:
        logger.error("OrcaHub member push skipped: organization %s has no OrcaHub id", org.id)
        return NOT_DELIVERED
    content = json.dumps({
        # important: OrcaHub refuses a key that belongs to another organization by this id. Without it
        # the change would land in whatever organization the key belongs to.
        "organizationExternalId": org.external_id,
        "members": [
            {
                "email": m["email"],
                "name": m.get("name"),
                "role": _ROLE_TO_ORCAHUB.get(m.get("role", "tenant"), "tenant"),
                "action": m.get("action", "upsert"),
            }
            for m in members
        ],
    }).encode()

    async for creds in orcahub_credentials_in_turn(org, owner_keys):
        try:
            _status, head = await post_to_app(
                f"{creds['app_url'].rstrip('/')}/api/external/members/sync",
                content=content,
                headers={
                    "Content-Type": "application/json",
                    "X-API-Key-ID": creds["api_key_id"],
                    "X-API-Key-Secret": creds["api_key_secret"],
                },
            )
        except SafeHTTPError as e:
            logger.error("OrcaHub member push for org %s failed on key %s: %s", org.id, creds["api_key_id"], e)
            # Only these say the key is the wrong one and nothing was written.
            if e.status_code in (401, 409):
                continue
            return NOT_DELIVERED
        except Exception as e:  # noqa: BLE001 - the change is already saved here
            logger.error("OrcaHub member push for org %s failed: %s", org.id, type(e).__name__)
            return NOT_DELIVERED
        data, note = _read_push(head, any(m.get("action", "upsert") == "upsert" for m in members))
        logger.log(
            logging.WARNING if note else logging.INFO,
            "Pushed %d member(s) of org %s to OrcaHub: synced=%s, removed=%s, left out=%s",
            len(members), org.id, data.get("synced", 0), data.get("removed", 0),
            [field for field, _note in _LEFT_OUT if data.get(field)],
        )
        return MemberPush(delivered=True, note=note)
    return NOT_DELIVERED


async def push_members_to_orcahub(
    db: AsyncSession,
    org_id: int,
    members: List[Dict[str, Any]],
) -> MemberPush:
    """Tell OrcaHub about member changes in one organization, when OrcaHub manages it."""
    org = (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one_or_none()
    if not org:
        logger.warning(f"Org {org_id} not found for OrcaHub push")
        return NOT_MANAGED
    return await _push_to(org, await owner_key_ids(db, org.id), members)


async def push_member_removal_to_orcahub(
    db: AsyncSession,
    user_email: str,
    org_ids: List[int],
) -> MemberPush:
    """Tell OrcaHub a user left the given organizations, one call for each that it manages.

    important: only the organizations the removal left. A "remove" sent to every keyed OrcaHub
    organization would let a partner clearing a tenant from its own organization also drop that
    person from another partner's organization on the next sync.
    """
    if not org_ids:
        return NOT_MANAGED
    result = await db.execute(
        select(Organization).where(
            and_(
                Organization.id.in_(sorted(set(org_ids))),
                Organization.source == "orcahub",
                Organization.api_key_id.isnot(None),
            )
        ).order_by(Organization.id)
    )
    orgs = result.scalars().all()
    owners = await owners_of(db, [org.id for org in orgs])
    # Side by side: one after another, an OrcaHub that does not answer would hold the request for its
    # whole timeout once per organization.
    pushes = await asyncio.gather(*(
        _push_to(
            org, [row.api_key_id for row in owners.get(org.id, [])], [{"email": user_email, "action": "remove"}]
        )
        for org in orgs
    ))
    return next((push for push in pushes if not push.delivered), None) or next(
        (push for push in pushes if push.note), MemberPush(delivered=bool(pushes))
    )
