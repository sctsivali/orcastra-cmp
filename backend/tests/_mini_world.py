"""Mini operators beside the organizations and clusters of the access tests.

The clusters, organizations and requests are tests._cluster_access_world's. Every address there that
an organization names also has an operator here, so Mini's own directory answers about its role.
"""

import base64
import json
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Optional, Set

import pytest
from sqlalchemy import select, text

from app.core.auth import AuthenticatedUser
from app.core.database import Base
from app.editions import use_edition
from app.editions.mini import identities, tokens
from app.models.mini_identity_models import AuditLogEntry, LocalIdentity, LocalIdentityCertificate
from app.services import authentik_sync
from tests import _cluster_access_world as access

ROLES = {
    access.ADMIN: "admin", access.RUNNER: "partner", access.OTHER_RUNNER: "partner", access.LONER: "partner",
    access.ASKER.lower(): "partner", access.STRANGER: "partner", access.TENANT: "tenant",
}


def uuid_of(email: str) -> str:
    return f"uuid-{email.lower()}"[:36]


def session_of(uuid: str, email: str, role: str, fingerprint: str) -> AuthenticatedUser:
    """Who a request comes from once its token and certificate were accepted."""
    group = f"role_{role}"
    return AuthenticatedUser(
        user_id=email, email=email, groups=[group], roles=[group],
        raw_claims={"iss": tokens.ISSUER, "sub": uuid, "email": email, "groups": [group], "iat": int(time.time()) + 60,
                    "cnf": {"x5t#S256": base64.urlsafe_b64encode(bytes.fromhex(fingerprint)).decode().rstrip("=")}},
    )


def user(email: str, role: Optional[str] = None) -> AuthenticatedUser:
    number = list(ROLES).index(email.lower()) + 1
    return session_of(uuid_of(email), email.lower(), role or ROLES[email.lower()], f"{number:064x}")


async def world() -> Any:
    db = await access.world()
    engine = db.sync.get_bind()
    # The lock Postgres takes for the transaction. One connection has nobody to wait for.
    raw = engine.raw_connection()
    raw.driver_connection.create_function("pg_advisory_xact_lock", 1, lambda _key: None)
    raw.close()
    with engine.begin() as conn:
        # SQLite has no JSONB column to create.
        conn.execute(text("CREATE TABLE audit_log (id INTEGER PRIMARY KEY, " + ", ".join(
            f"{column.name} TEXT" for column in AuditLogEntry.__table__.columns if column.name != "id") + ")"))
    Base.metadata.create_all(engine, tables=[LocalIdentity.__table__, LocalIdentityCertificate.__table__])
    with engine.begin() as conn:
        # SQLite drops the predicate of a partial index, which would allow one operator per role.
        conn.execute(text("DROP INDEX IF EXISTS uq_local_identities_single_bootstrap_admin"))
    for number, (email, role) in enumerate(ROLES.items(), start=1):
        db.add(LocalIdentity(
            id=number, uuid=uuid_of(email), email=email, common_name=email, role=role, status="active",
            owner_org_id=access.LOCAL if role == "tenant" else None,
        ))
    await db.commit()
    db.add_all(LocalIdentityCertificate(
        identity_id=number, fingerprint=f"{number:064x}", common_name="c", status="active",
    ) for number in range(1, len(ROLES) + 1))
    # A second Administrator, so the first one can be changed.
    db.add(LocalIdentity(id=50, uuid="uuid-second-admin", email="second@example.test", common_name="s", role="admin",
                         status="active"))
    await db.commit()
    db.add(LocalIdentityCertificate(identity_id=50, fingerprint="f" * 64, common_name="s", status="active"))
    await db.commit()
    return db


async def issued(db: Any, email: str, by: Optional[str], fingerprint: str, *, renewed_from: Optional[str] = None,
                 action: str = "identity.certificate_issue") -> None:
    """Give this operator another certificate, with the audit row that says who holds its key."""
    owner = await identity(db, email)
    first = None if renewed_from is None else (await db.execute(select(LocalIdentityCertificate.id).where(
        LocalIdentityCertificate.fingerprint == renewed_from))).scalar_one()
    db.add(LocalIdentityCertificate(identity_id=owner.id, fingerprint=fingerprint, common_name="c", status="active",
                                    renewed_from_id=first))
    if by is not None:
        await db.execute(text("INSERT INTO audit_log (action, target_id, actor_email, details) VALUES (:a, :t, :by, :d)"), {
            "a": action, "t": owner.uuid, "by": by, "d": json.dumps({"fingerprint": fingerprint})})
    await db.commit()


async def active(db: Any, email: str) -> Set[str]:
    owner = await identity(db, email)
    return set((await db.execute(select(LocalIdentityCertificate.fingerprint).where(
        LocalIdentityCertificate.identity_id == owner.id, LocalIdentityCertificate.status == "active"))).scalars())


async def identity(db: Any, email: str) -> LocalIdentity:
    return (await db.execute(
        select(LocalIdentity).where(LocalIdentity.email == email.lower()).execution_options(populate_existing=True)
    )).scalar_one()


@pytest.fixture
def mini(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run as Mini, with its directory reading whatever session `mini["db"]` holds."""
    from app.editions.mini import EDITION

    holder: Dict[str, Any] = {}

    @asynccontextmanager
    async def session() -> AsyncIterator[Any]:
        yield holder["db"]

    monkeypatch.setattr(identities, "async_session_maker", session)
    identities.forget()
    use_edition(EDITION)
    monkeypatch.setattr(authentik_sync, "_instance", None)
    yield holder
    use_edition(None)
    identities.forget()
