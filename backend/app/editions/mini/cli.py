"""Host-side recovery for Mini, run inside the backend container by someone with root on the host.

    docker exec -it <prefix>-backend python -m app.editions.mini.cli recover-admin --email you@example.org
    docker exec -it <prefix>-backend python -m app.editions.mini.cli revoked-access
    sudo orcastra recover-admin you@example.org        (the snap)
    sudo orcastra revoked-access

`recover-admin` issues a new Administrator certificate when no Administrator can sign in (every Administrator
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


async def revoked_access(args: argparse.Namespace) -> int:
    """List what operators who lost their access before 1.1.0 left working, or end it."""
    from app.editions.mini import leftover_access as left
    from app.editions.mini.audit import attach_sink

    try:
        found = await left.find()
    except Exception as exc:  # noqa: BLE001 - said in words, for somebody at a terminal
        if not args.summary:
            print(f"The key store is sealed or does not answer ({type(exc).__name__}). Nothing was changed.", file=sys.stderr)
        return 1
    if args.summary:
        line = left.summary(found)
        if line:
            print(line)
        return 0
    if args.end or args.end_all:
        attach_sink()
        people = [args.end] if args.end else [one.email for one in found.operators]
        failed = 0
        for email in people:
            try:
                ended = await left.end(email, issued_certificates=args.issued_certificates)
            except left.Refused as refused:
                print(f"{refused} Nothing was changed for {email}.", file=sys.stderr)
                failed = 1
                continue
            print(f"{email}: API keys and cluster certificates end within a minute."
                  + (f" {ended} sign-in certificate(s) they issued ended." if args.issued_certificates else ""))
        if not people:
            print("Nothing is left of operators who were revoked or deleted.")
        elif not failed:
            print("A cluster that does not answer is asked again until it does.")
        return failed
    if not found.operators:
        print("Nothing is left of operators who were revoked or deleted.")
    for one in found.operators:
        print(f"{one.email} ({one.status})")
        for title, names in (("API keys that still work", one.keys), ("Cluster certificates", one.certificates),
                             ("Issued the sign-in certificate of", one.issued)):
            if names:
                print(f"  {title}: {', '.join(names)}")
    if not found.complete:
        print("Some keys could not be read, so this list may be short.")
    if found.operators:
        print("\nAn integration may use one of these keys. Rotate a key you still need on the API Keys page first: "
              "it is yours from then on.\n"
              "End the rest by running this again with --end EMAIL, or --end-all for everybody above.\n"
              "Add --issued-certificates to also end the sign-in certificates they issued. Operators without "
              "another one need a new certificate to sign in.")
    return 0


def parse(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.editions.mini.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("recover-admin", help="issue an Administrator certificate when no Administrator can sign in")
    rec.add_argument("--email", required=True)
    rec.add_argument("--out-dir", default=DOCKER_CONFIG)
    rec.add_argument("--force", action="store_true")
    ver = sub.add_parser("verify", help="operators, Administrators and the audit chain, for upgrades and support")
    ver.add_argument("--json", action="store_true")
    old = sub.add_parser("revoked-access", help="list or end what revoked and deleted operators left working")
    which = old.add_mutually_exclusive_group()
    which.add_argument("--end", metavar="EMAIL", help="end what this operator made")
    which.add_argument("--end-all", action="store_true", help="end what all of them made")
    which.add_argument("--summary", action="store_true", help="one line, or nothing when nothing is left")
    old.add_argument("--issued-certificates", action="store_true",
                     help="with --end or --end-all: also the sign-in certificates they issued for others")
    args = parser.parse_args(argv)
    if args.command == "revoked-access" and args.issued_certificates and not (args.end or args.end_all):
        parser.error("--issued-certificates goes with --end or --end-all")
    return args


def main(argv=None) -> int:
    args = parse(argv)
    if args.command == "revoked-access":
        return asyncio.run(revoked_access(args))
    if args.command == "recover-admin":
        return asyncio.run(recover_admin(args.email, args.out_dir, args.force))
    if args.command == "verify":
        return asyncio.run(verify(args.json))
    return 1


if __name__ == "__main__":
    sys.exit(main())
