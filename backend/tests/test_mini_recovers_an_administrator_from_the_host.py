"""`recover-admin` works in a process of its own, where nothing has started the audit log.

It is the only way in when every Administrator certificate is lost, so it runs exactly as the operator
runs it: through main(), with no handler on the audit logger and Python's default log level.
"""

import logging
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from typing import Any, List

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.editions.mini import audit, cli, identities, issuing
from app.models.mini_identity_models import LocalIdentityCertificate
from tests._cluster_access_world import ADMIN, TENANT
from tests._mini_world import identity, mini, world  # noqa: F401


@pytest.fixture
def shell(monkeypatch: pytest.MonkeyPatch, mini, tmp_path) -> Any:  # noqa: F811
    """A fresh process: nobody configured logging, and the chain writer is only recorded."""
    import asyncio

    from app.core import database

    written: List[Any] = []
    mini["db"] = asyncio.run(world())

    @asynccontextmanager
    async def session() -> Any:
        yield mini["db"]

    async def write_now(record: Any, session: Any = None) -> None:
        written.append((record["action"], session is mini["db"]))

    async def issue_bundle(email: str, **_kw: Any) -> Any:
        return SimpleNamespace(
            certificate=SimpleNamespace(common_name="ops-1", fingerprint="ab" * 32, serial="1", not_after=None),
            pfx=b"pfx", password="shown-once", filename="x.p12",
        )

    monkeypatch.setattr(database, "async_session_maker", session)
    monkeypatch.setattr(issuing, "issue_bundle", issue_bundle)
    monkeypatch.setattr(audit, "get_writer", lambda: SimpleNamespace(write_now=write_now))
    logger = logging.getLogger("orcastra.audit")
    before = (logger.handlers[:], logger.level, logger.propagate, logging.getLogger().level)
    logger.handlers, logger.level = [], logging.NOTSET
    logging.getLogger().setLevel(logging.WARNING)
    logger.manager._clear_cache()
    yield SimpleNamespace(db=mini["db"], written=written, out=tmp_path)
    logger.handlers, logger.propagate = before[0], before[2]
    logger.setLevel(before[1])
    logging.getLogger().setLevel(before[3])


def test_a_lost_administrator_gets_a_certificate_and_the_recovery_is_on_the_chain(shell, capsys) -> None:
    import asyncio

    code = cli.main(["recover-admin", "--email", TENANT, "--out-dir", str(shell.out), "--force"])
    assert code == 0
    [bundle] = list(shell.out.iterdir())
    assert bundle.read_bytes() == b"pfx" and bundle.stat().st_mode & 0o777 == 0o600
    assert "shown-once" in capsys.readouterr().out
    assert shell.written == [("identity.recover_admin", True)], "in the transaction that changes the role"
    recovered = asyncio.run(identity(shell.db, TENANT))
    assert (recovered.role, recovered.status) == ("admin", "active")
    rows = asyncio.run(shell.db.execute(select(LocalIdentityCertificate.fingerprint, LocalIdentityCertificate.status)
                                        .where(LocalIdentityCertificate.identity_id == recovered.id)
                                        .order_by(LocalIdentityCertificate.id))).all()
    assert [tuple(row) for row in rows][-1] == ("ab" * 32, "active") and {row.status for row in rows[:-1]} == {"revoked"}


@pytest.mark.parametrize("where", ["missing", "a-file"])
def test_a_folder_it_cannot_write_to_is_said_before_anything_changes(shell, capsys, where) -> None:
    """The key exists nowhere else, so a certificate it could not write would be an Administrator nobody can use."""
    import asyncio

    (shell.out / "a-file").write_text("")
    code = cli.main(["recover-admin", "--email", TENANT, "--out-dir", str(shell.out / where), "--force"])
    said = capsys.readouterr()
    assert code == 2 and "Nothing was changed" in said.err and "shown-once" not in said.out
    assert shell.written == [] and asyncio.run(identity(shell.db, TENANT)).role == "tenant"


def test_a_refused_certificate_is_explained_and_leaves_no_empty_file(shell, monkeypatch, capsys) -> None:
    async def sealed(_email: str, **_kw: Any) -> Any:
        raise HTTPException(503, detail="Vault refused the certificate; check that it is unsealed (Host Health)")

    monkeypatch.setattr(issuing, "issue_bundle", sealed)
    assert cli.main(["recover-admin", "--email", TENANT, "--out-dir", str(shell.out), "--force"]) == 1
    assert "check that it is unsealed" in capsys.readouterr().err
    assert list(shell.out.iterdir()) == [] and shell.written == []


@pytest.mark.parametrize("fails", ["disk", "commit"])
def test_a_certificate_that_could_not_be_saved_changes_nothing(shell, monkeypatch, fails) -> None:
    """Written before it is committed: the other order leaves an Administrator nobody holds a key for."""
    import asyncio

    async def no_commit() -> None:
        raise RuntimeError("the database went away")

    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    if fails == "disk":
        monkeypatch.setattr(cli.os, "fsync", full)
    else:
        monkeypatch.setattr(shell.db, "commit", no_commit)
    with pytest.raises((OSError, RuntimeError)) if fails == "commit" else nullcontext():
        assert cli.main(["recover-admin", "--email", TENANT, "--out-dir", str(shell.out), "--force"]) == 2
    asyncio.run(shell.db.rollback())
    assert list(shell.out.iterdir()) == [] and asyncio.run(identity(shell.db, TENANT)).role == "tenant"


def test_it_waits_for_a_change_to_operators_before_it_reads_one(shell, monkeypatch) -> None:
    """A Partner's certificate for the same operator would otherwise land after the others were revoked."""
    order: List[str] = []
    execute = shell.db.execute

    async def noted(statement: Any, *args: Any, **kw: Any) -> Any:
        order.append(str(statement))
        return await execute(statement, *args, **kw)

    monkeypatch.setattr(shell.db, "execute", noted)
    assert cli.main(["recover-admin", "--email", TENANT, "--out-dir", str(shell.out), "--force"]) == 0
    lock = next(number for number, statement in enumerate(order) if "pg_advisory_xact_lock" in statement)
    reads = [number for number, statement in enumerate(order) if "local_identities" in statement and "UPDATE" not in statement]
    assert lock < reads[-1] and all(number > lock for number in reads if "lower" in order[number])


def test_it_leaves_no_second_copy_of_the_sink(shell) -> None:
    for _ in range(2):
        audit.attach_sink()
    sinks = [h for h in logging.getLogger("orcastra.audit").handlers if isinstance(h, audit.AuditSink)]
    assert len(sinks) == 1


def test_it_refuses_while_an_administrator_can_sign_in(shell, monkeypatch, capsys) -> None:
    async def signs_in() -> bool:
        return True

    monkeypatch.setattr(identities, "active_admin_exists", signs_in)
    assert cli.main(["recover-admin", "--email", ADMIN, "--out-dir", str(shell.out)]) == 2
    assert not list(shell.out.iterdir()) and shell.written == []
    assert "can still sign in" in capsys.readouterr().err


@pytest.mark.parametrize("docker", [False, True])
def test_it_names_the_folder_the_operator_can_open(shell, monkeypatch, capsys, docker: bool) -> None:
    """In Docker the file sits in a folder the host knows by another name; elsewhere the path is the path."""
    if docker:
        monkeypatch.setattr(cli, "DOCKER_CONFIG", str(shell.out))
    assert cli.main(["recover-admin", "--email", ADMIN, "--out-dir", str(shell.out), "--force"]) == 0
    said = capsys.readouterr().out
    assert str(next(shell.out.iterdir())) in said and ("config/backend" in said) is docker
