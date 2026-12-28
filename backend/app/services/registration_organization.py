"""Which organization a newly registered cluster belongs to.

important: being in an organization does not say its people may have your cluster, and whoever runs
the organization holds all of it. Any Partner can add any address as a member, or mint an API key and
sync any address in as a partner. An Administrator can make anybody a partner, and OrcaHub makes
every buyer a tenant of the seller. None of it asks that person, so a cluster goes by itself only to
an organization its registrant created. A partner of any other one has to say.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional, Sequence, Tuple

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import org_scope
from app.core.org_scope import OrgRow
from app.editions import current_edition
from app.services.cluster_parties import RUNNING_ROLES

NOT_YOURS = "You can't register a cluster into that organization. Pick one from the list."
CHANGED = "The organizations you belong to have changed. Reload the page and check who the cluster will belong to."
SAY_WHICH = (
    "Choose who this cluster belongs to. Somebody else added you to an organization, so nothing is assumed. "
    "Reload the page if it does not ask."
)


@dataclass(frozen=True)
class Place:
    """An organization, or the registrant's own name when there is no id."""

    organization_id: Optional[int] = None
    name: Optional[str] = None
    # The registrant runs it, so they keep deciding about the cluster.
    runs: bool = False
    # Who put them there, when they did not create it.
    added_by: Optional[str] = None


OWN_NAME = Place()


@dataclass(frozen=True)
class Places:
    # None when the person has to say.
    default: Optional[Place]
    options: Tuple[Place, ...]
    # Whether the person holds any row at all, a purchase included.
    in_an_organization: bool

    @property
    def leaves_a_choice(self) -> bool:
        """Whether there is an organization to keep a cluster from. The page sends the own name also
        when it is the only place, and those clusters follow their owner into the one they connect."""
        return any(place != OWN_NAME for place in self.options)


@dataclass(frozen=True)
class Destination:
    """Where one registration puts its cluster, and what the person who made it is told."""

    place: Place
    offered: Places
    # The registrant asked for their own name although an organization was offered.
    own_name_chosen: bool = False

    def sentence(self, *, under_own_name: bool) -> Optional[str]:
        if self.place.name:
            return f"The cluster belongs to {self.place.name}."
        if not under_own_name:
            return None
        if self.offered.in_an_organization:
            return "The cluster is registered under your name, so only you and administrators can manage it."
        next_step = current_edition().organization_next_step or "complete the OrcaHub integration to assign it to yours."
        return (
            "The cluster is registered under your name. Your account is not linked to an organization yet: "
            f"{next_step}"
        )


async def places(db: AsyncSession, email: str) -> Places:
    """Where this person may register a cluster, and where it goes when they do not say."""
    rows = await org_scope.org_rows_for_email(email, db)
    created = [Place(row.id, row.name, runs=True) for row in rows if _created(row)]
    others = [row for row in rows if not _created(row)]
    partner = [Place(row.id, row.name, True, _added_by(row)) for row in others if row.role in RUNNING_ROLES]
    # A tenant only buys from the organization, so it is never offered.
    member = [
        Place(row.id, row.name, False, _added_by(row))
        for row in others if row.role not in (None, "tenant", *RUNNING_ROLES)
    ]
    options: List[Place] = [*created]
    if partner or not created:
        options.append(OWN_NAME)
    options += partner
    if not created:
        options += member
    return Places(None if partner else options[0], tuple(options), bool(rows))


async def created_organization(db: AsyncSession, email: str) -> Optional[int]:
    """The first organization this person created. Their own-name clusters may move there."""
    rows = await org_scope.org_rows_for_email(email, db)
    return next((row.id for row in rows if _created(row)), None)


def _created(row: OrgRow) -> bool:
    """important: only a local one. Provisioning stamps the seller as the creator of each buyer's."""
    return row.created and row.source == "local"


def _added_by(row: OrgRow) -> Optional[str]:
    """important: a synced row is not OrcaHub's word. Any Partner's API key can write one."""
    from app.routers.integrations import SYNC_INVITER

    return "An integration" if row.invited_by == SYNC_INVITER else row.invited_by


def choose(
    offered: Places, organization_id: Optional[int], own_name: bool, *, already_own: bool = False
) -> Optional[Place]:
    """The place asked for, or the default; None when the person still has to say.

    `already_own` is a cluster they hold under their own name, which they may always keep. 403 for an
    organization that is not offered, whether it exists or not.
    """
    if own_name:
        if already_own or OWN_NAME in offered.options:
            return OWN_NAME
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=CHANGED)
    if organization_id is None:
        return offered.default
    for place in offered.options:
        if place.organization_id == organization_id:
            return place
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_YOURS)


def settled(chosen: Optional[Place]) -> Place:
    if chosen is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=SAY_WHICH)
    return chosen


def keep_the_holder(
    chosen: Optional[Place], offered: Places, rows: Sequence[Any], *, email: str, asked: bool, kept: bool = False
) -> Place:
    """Where a cluster that is already registered stays when `email` registers it again.

    `rows` are its ownership rows (organization_id, registered_by, source, name). Registering again
    changes the address and the certificate, never who holds the cluster. The one move is from
    somebody's own name into an organization they run. `kept` says they chose their own name before,
    and then that move has to be asked for.
    """
    # A sale names no registrant, and is not who the cluster belongs to.
    holders = [row for row in rows if row[1] is not None] or list(rows)
    ids = [row[0] for row in holders]
    held = next((place for place in offered.options if place != OWN_NAME and place.organization_id in ids), None)
    if held is None and holds_own_name(rows, email):
        held = OWN_NAME
    if held is None:
        # Somebody else's, registered again by an Administrator: it stays theirs whatever was picked,
        # and the answer says so. Adding a holder on purpose is what binding it to one is for.
        return Place(holders[0][0], holders[0][3])
    if chosen is None or chosen == held:
        return held
    if held == OWN_NAME and chosen.runs and (asked or not kept):
        return chosen
    if not asked:
        return held
    if chosen != OWN_NAME and chosen.organization_id in ids:
        return chosen
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"This cluster already belongs to {held.name or 'you'}. Registering it again does not move it.",
    )


def holds_own_name(rows: Sequence[Any], email: str) -> bool:
    return any(row[0] is None and row[1] == email for row in rows)
