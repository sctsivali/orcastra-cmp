"""Hold each email address to the identity-provider account it first signed in as.

Organization membership, ownership checks and audit rows are keyed by the `email` claim. An identity
provider that let one account take another's address (a user editing their own email, a source that
enrolls without verifying) would hand that account every organization of the address's real owner.
The first subject an (issuer, email) pair is seen with is stored; a later token for that email with
another subject is refused and recorded. An Administrator clears the row when an account was
legitimately recreated, and the next sign-in binds again.

A matching pair is remembered per worker for a few minutes, so a request costs a database read only
then. A mismatch is never answered from memory: it is always read again, so a reset takes effect at
the next request. A database that cannot answer refuses (503) rather than letting the token through.

Break glass, for a provider whose subjects all changed (its sub mode changed, its database was
rebuilt): `docker exec -it <backend> python -m app.services.identity_binding reset --all`.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.models.db_models import IdentityBinding

logger = logging.getLogger(__name__)

CACHE_SECONDS = 300.0
_LAST_SEEN_EVERY = timedelta(days=1)
_bound: Dict[Tuple[str, str], Tuple[str, float]] = {}


class IdentityMismatch(Exception):
    """The email is bound to another subject at this issuer."""


def _default_sessions() -> Callable[[], Any]:
    from app.core.database import async_session_maker

    return async_session_maker


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def check(
    issuer: str,
    email: Optional[str],
    subject: Optional[str],
    *,
    sessions: Optional[Callable[[], Any]] = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Return when the token's subject is the one bound to its email; raise IdentityMismatch if not.

    A token without an email or a subject has nothing an organization is keyed by, so it passes.
    """
    address = (email or "").strip().lower()
    if not issuer or not address or not subject:
        return
    key = (issuer, address)
    remembered = _bound.get(key)
    if remembered is not None and remembered[0] == subject and remembered[1] > clock():
        return

    factory = sessions or _default_sessions()
    async with factory() as db:
        row = await db.scalar(
            select(IdentityBinding).where(IdentityBinding.issuer == issuer, IdentityBinding.email == address)
        )
        if row is None:
            db.add(IdentityBinding(issuer=issuer, email=address, subject=subject))
            try:
                await db.commit()
            except IntegrityError:
                # Two first sign-ins raced; the other one's row decides.
                await db.rollback()
                row = await db.scalar(
                    select(IdentityBinding).where(
                        IdentityBinding.issuer == issuer, IdentityBinding.email == address
                    )
                )
            else:
                logger.info("Bound a sign-in identity for issuer %s", issuer)
                _bound[key] = (subject, clock() + CACHE_SECONDS)
                return
        if row is None or row.subject != subject:
            _bound.pop(key, None)
            raise IdentityMismatch(address)
        now = datetime.now(timezone.utc)
        last_seen = _aware(row.last_seen_at)
        if last_seen is None or now - last_seen > _LAST_SEEN_EVERY:
            row.last_seen_at = now
            await db.commit()
    _bound[key] = (subject, clock() + CACHE_SECONDS)


async def reset(
    email: Optional[str] = None,
    *,
    issuer: Optional[str] = None,
    everything: bool = False,
    sessions: Optional[Callable[[], Any]] = None,
) -> int:
    """Remove bindings so the next sign-in binds again. Returns how many rows went."""
    address = (email or "").strip().lower()
    if not everything and not address and not issuer:
        raise ValueError("name an email, an issuer, or everything")
    statement = delete(IdentityBinding)
    if address:
        statement = statement.where(IdentityBinding.email == address)
    if issuer:
        statement = statement.where(IdentityBinding.issuer == issuer)
    factory = sessions or _default_sessions()
    async with factory() as db:
        result = await db.execute(statement)
        await db.commit()
    for key in [k for k in _bound if (not address or k[1] == address) and (not issuer or k[0] == issuer)]:
        _bound.pop(key, None)
    return int(result.rowcount or 0)


def forget_remembered() -> None:
    """Drop the per-worker memory (tests)."""
    _bound.clear()


def _main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.services.identity_binding")
    sub = parser.add_subparsers(dest="command", required=True)
    reset_cmd = sub.add_parser("reset", help="let the next sign-in bind again")
    reset_cmd.add_argument("--email")
    reset_cmd.add_argument("--issuer")
    reset_cmd.add_argument("--all", action="store_true", dest="everything")
    args = parser.parse_args()
    removed = asyncio.run(reset(args.email, issuer=args.issuer, everything=args.everything))
    print(f"Removed {removed} identity binding(s). The next sign-in of each address binds again.")


if __name__ == "__main__":
    _main()
