"""Read only: where every purchase of a cluster stands, for use before an upgrade.

The backend image does not ship ``scripts/``, so feed the file to the running backend's interpreter:

    docker exec -i <backend> python - < backend/scripts/report_ended_sales.py

A purchase is a binding OrcaHub made by provisioning: nobody registered the cluster for that
organization and no Administrator bound it. From the release after 1.1.0 a purchase that gives no
access any more stops limiting everybody else on its cluster. This prints what that rule will read:

  active     the paid term runs
  retention  the paid term is over and the buyer still sees its resources
  ended      nothing bought gives access any more, so the cluster is no longer held by this buyer
  suspect    active or in retention, but no owner key works, so OrcaHub cannot end it; an
             Administrator ends it in Manage Clusters
  unread     active or in retention, and the owner key could not be read; run the report again

An Administrator's bind made before 1.0.1 was stored without the Administrator's name and looks the
same as a purchase. An ended row whose organization has partners or local rules may be one: it is
marked, and it is kept as a holder by unbinding the cluster and binding it again as an Administrator.

It works against a backend of 1.0.1 or later. Nothing is written and no address is printed.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

WORKING = ("active", "expiring")


def _print_table(rows: Sequence[Sequence[object]], header: Sequence[str]) -> None:
    widths = [max(len(str(row[i])) for row in (header, *rows)) for i in range(len(header))]
    for row in (header, ["-" * width for width in widths], *rows):
        print("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip())


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def _phase(terms: List[Tuple[Optional[datetime], Optional[datetime]]], now: datetime, enforced: bool) -> str:
    """Kept in here, because the backend this runs in may be older than the rule it reports on."""
    live = [term for term, access in terms if not enforced or access is None or _aware(access) > now]
    if not live:
        return "ended"
    if not enforced or any(term is None or _aware(term) > now for term in live):
        return "active"
    return "retention"


async def _key_states(key_ids: Set[str]) -> Dict[str, str]:
    """How each owner key stands. An unreadable one is `unknown`, never taken for a missing one."""
    from app.routers.integrations import get_vault_integrations_client
    from app.services import key_grant_hygiene
    from app.services.integration_key_ownership import key_state

    vault_client = get_vault_integrations_client()
    out: Dict[str, str] = {}
    for key_id in sorted(key_ids):
        metadata, why = await asyncio.to_thread(key_grant_hygiene.read_key_metadata_for_report, vault_client, key_id)
        out[key_id] = key_state(metadata, missing=why == "missing", unknown=metadata is None and why != "missing")
    return out


async def run() -> int:
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.core.database import async_session_maker
    from app.models.db_models import (
        Organization,
        OrganizationCluster,
        OrganizationMember,
        OrganizationOwnerKey,
        TenantAccessPolicy,
        TenantPolicyRule,
    )

    enforced = bool(getattr(get_settings(), "tenant_term_enforcement_enabled", True))
    async with async_session_maker() as db:
        purchases = (await db.execute(
            select(Organization.id, Organization.name, Organization.api_key_id, OrganizationCluster.cluster_id)
            .join(OrganizationCluster, OrganizationCluster.organization_id == Organization.id)
            .where(
                Organization.source == "orcahub",
                OrganizationCluster.registered_by.is_(None),
                OrganizationCluster.granted_by.is_(None),
            )
            .order_by(OrganizationCluster.cluster_id, Organization.name)
        )).all()
        org_ids = sorted({row.id for row in purchases})
        policies = (await db.execute(
            select(TenantAccessPolicy.organization_id, TenantPolicyRule.cluster_id, TenantAccessPolicy.source,
                   TenantAccessPolicy.term_ended_at, TenantAccessPolicy.access_ends_at)
            .join(TenantPolicyRule, TenantPolicyRule.policy_id == TenantAccessPolicy.id)
            .where(TenantAccessPolicy.organization_id.in_(org_ids))
        )).all()
        partners = set((await db.execute(
            select(OrganizationMember.organization_id)
            .where(OrganizationMember.organization_id.in_(org_ids), OrganizationMember.role == "partner")
        )).scalars().all())
        owners: Dict[int, Set[str]] = {row.id: {row.api_key_id} if row.api_key_id else set() for row in purchases}
        for org_id, key_id in (await db.execute(
            select(OrganizationOwnerKey.organization_id, OrganizationOwnerKey.api_key_id)
            .where(OrganizationOwnerKey.organization_id.in_(org_ids))
        )).all():
            owners[org_id].add(key_id)

    terms: Dict[Tuple[int, str], List[Tuple[Optional[datetime], Optional[datetime]]]] = {}
    local: Set[Tuple[int, str]] = set()
    for org_id, cluster_id, source, term_ended_at, access_ends_at in policies:
        if source == "orcahub":
            terms.setdefault((org_id, cluster_id), []).append((term_ended_at, access_ends_at))
        else:
            local.add((org_id, cluster_id))

    states = await _key_states({key_id for keys in owners.values() for key_id in keys})
    now = datetime.now(timezone.utc)
    rows: List[Tuple[Any, ...]] = []
    counts: Dict[str, int] = {}
    for purchase in purchases:
        pair = (purchase.id, purchase.cluster_id)
        phase = _phase(terms.get(pair, []), now, enforced)
        # A local rule outlives the purchase where paid terms are not enforced.
        if phase == "ended" and not enforced and pair in local:
            phase = "active"
        keys = {states[key_id] for key_id in owners[purchase.id]}
        note = ""
        if phase == "ended":
            if pair not in terms and (purchase.id in partners or pair in local):
                note = "may be an Administrator's bind from before 1.0.1"
        elif not keys & set(WORKING):
            note = f"was {phase}; owner key: {', '.join(sorted(keys)) or 'none'}"
            phase = "unread" if "unknown" in keys else "suspect"
        counts[phase] = counts.get(phase, 0) + 1
        rows.append((purchase.cluster_id, purchase.id, purchase.name, phase, note))

    if rows:
        _print_table(rows, ["cluster", "org", "organization", "purchase", "note"])
    summary = ", ".join(f"{phase} {counts[phase]}" for phase in ("active", "retention", "ended", "suspect", "unread")
                        if phase in counts)
    print(f"{len(rows)} purchase(s)" + (f": {summary}" if summary else ""))
    if not enforced:
        print("paid terms are not enforced on this deployment (TENANT_TERM_ENFORCEMENT_ENABLED is off)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
