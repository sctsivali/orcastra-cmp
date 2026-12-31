"""Host-side recovery for Mini, run inside the backend container by someone with root on the host.

    docker exec -it <prefix>-backend python -m app.editions.mini.cli recover-admin --email you@example.org
    sudo orcastra recover-admin you@example.org        (the snap)

Issues a new Administrator certificate when no Administrator can sign in (every Administrator
certificate lost, revoked or expired). The .p12 is written to /app/config (the deployment's config/backend
directory on the host) or to --out-dir, and its password printed once on this terminal. Shell access to the host is
the authority here, the same authority that can read the database and Vault keys.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from typing import Any, BinaryIO

from sqlalchemy import func, select, update

# The folder a Docker deployment mounts from config/backend.
DOCKER_CONFIG = "/app/config"


async def recover_admin(email: str, out_dir: str, force: bool) -> int:
    from fastapi import HTTPException

    from app.editions.mini import identities

    if await identities.active_admin_exists() and not force:
        print("An Administrator can still sign in; ask them to issue a certificate instead "
              "(or pass --force to issue one anyway).", file=sys.stderr)
        return 2
    email = email.strip().lower()
    path = os.path.join(out_dir, f"recovered-admin-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.p12")
    try:
        # Before anything is issued: the key exists nowhere but in this file.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        print(f"Cannot write to {out_dir}: {exc.strerror}. Nothing was changed.", file=sys.stderr)
        return 2
    done = False
    try:
        with os.fdopen(fd, "wb") as fh:
            bundle = await _issue_administrator(email, fh)
        done = True
    except HTTPException as exc:
        print(f"No certificate was issued: {exc.detail}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Cannot write to {out_dir}: {exc.strerror or exc}. Nothing was changed.", file=sys.stderr)
        return 2
    finally:
        if not done:
            os.unlink(path)
    on_the_host = " (on the host: the deployment's config/backend directory)" if out_dir == DOCKER_CONFIG else ""
    print(f"Administrator certificate for {email} written to {path}{on_the_host}.")
    print(f"Import password (shown once): {bundle.password}")
    print("Import it into your browser, sign in, then delete the file.")
    return 0


async def _issue_administrator(email: str, file: BinaryIO) -> Any:
    from app.core.database import async_session_maker
    from app.editions.mini import identities
    from app.editions.mini.audit import attach_sink, security_event
    from app.editions.mini.issuing import issue_bundle
    from app.editions.mini.placement import lock_operators
    from app.models.mini_identity_models import LocalIdentity, LocalIdentityCertificate

    attach_sink()
    bundle = await issue_bundle(email)
    async with async_session_maker() as session:
        await lock_operators(session)
        identity = (await session.execute(
            select(LocalIdentity).where(func.lower(LocalIdentity.email) == email)
        )).scalar_one_or_none()
        if identity is None:
            snapshot = await identities.create_identity(
                email=email, common_name=bundle.certificate.common_name, display_name=None, role="admin",
                created_by="recovery", issued_by="host-recovery", owner_org_id=None,
                fingerprint=bundle.certificate.fingerprint, serial=bundle.certificate.serial,
                not_after=bundle.certificate.not_after, cert_common_name=bundle.certificate.common_name, session=session,
            )
            target = snapshot.uuid
        else:
            now = datetime.now(timezone.utc)
            # important: certificates issued before this promotion may sit with someone else (the
            # Partner who issued a Tenant's, a lost laptop). Only the one written here gets the role.
            await session.execute(update(LocalIdentityCertificate).where(
                LocalIdentityCertificate.identity_id == identity.id, LocalIdentityCertificate.status == "active"
            ).values(status="revoked", revoked_at=now))
            identity.role, identity.status, identity.status_changed_by_role = "admin", "active", "admin"
            identity.tokens_valid_after = now
            await identities.add_certificate(identity.id, fingerprint=bundle.certificate.fingerprint,
                                             serial=bundle.certificate.serial, not_after=bundle.certificate.not_after,
                                             cert_common_name=bundle.certificate.common_name, renewed_from_id=None,
                                             session=session)
            target = identity.uuid
        await security_event("identity.recover_admin", target_type="identity", target_id=target, severity="critical",
                             actor_user_id="host-recovery",
                             details={"email": email, "fingerprint": bundle.certificate.fingerprint}, session=session)
        # important: on disk before the commit. The other order could revoke every certificate this
        # operator has and then lose the only new one.
        file.write(bundle.pfx)
        file.flush()
        os.fsync(file.fileno())
        await session.commit()
    return bundle


async def verify(as_json: bool) -> int:
    """What an upgrade or a support check needs, read from inside the backend: operators that can
    sign in, Administrators among them, and whether the audit chain verifies."""
    import json

    from app.core.database import async_session_maker
    from app.editions.mini import audit, identities
    from app.models.mini_identity_models import LocalIdentity

    async with async_session_maker() as db:
        operators = (await db.execute(select(func.count()).select_from(LocalIdentity))).scalar_one()
        active = (await db.execute(
            select(func.count()).select_from(LocalIdentity).where(LocalIdentity.status == "active")
        )).scalar_one()
    report = {
        "operators": operators,
        "active_operators": active,
        "administrator_can_sign_in": await identities.active_admin_exists(),
        "audit": await audit.verify(advance_anchor=False),
    }
    if as_json:
        print(json.dumps(report, default=str))
    else:
        print(f"operators: {operators} ({active} active)")
        print(f"an Administrator can sign in: {report['administrator_can_sign_in']}")
        print(f"audit chain valid: {report['audit']['valid']} ({report['audit']['checked']} rows)")
    return 0 if report["audit"]["valid"] else 3


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.editions.mini.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("recover-admin", help="issue an Administrator certificate when no Administrator can sign in")
    rec.add_argument("--email", required=True)
    rec.add_argument("--out-dir", default=DOCKER_CONFIG)
    rec.add_argument("--force", action="store_true")
    ver = sub.add_parser("verify", help="operators, Administrators and the audit chain, for upgrades and support")
    ver.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "recover-admin":
        return asyncio.run(recover_admin(args.email, args.out_dir, args.force))
    if args.command == "verify":
        return asyncio.run(verify(args.json))
    return 1


if __name__ == "__main__":
    sys.exit(main())
