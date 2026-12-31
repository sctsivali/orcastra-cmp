"""Somebody whose access ended before 1.1.0 kept the API keys and cluster certificates they made.

They are shown, and end when somebody with root on the host says so. Nothing here ends by itself, since
an integration may depend on a key.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import pytest
from sqlalchemy import select, text

from app.editions.mini import cli, health_checks, housekeeping, leftover_access
from app.models.access_ending_models import DONE, EVERYTHING, KEPT, WAITING, AccessEnding
from app.services import ended_access
from app.services.host_health.context import CheckContext
from tests._cluster_access_world import ADMIN, ASKER, RUNNER, STRANGER, TENANT
from tests._mini_world import active, identity, issued, mini, uuid_of, world  # noqa: F401
from tests.test_a_removed_person_loses_the_keys_they_made import KEYS, Store, store  # noqa: F401

GONE = ASKER.lower()


@pytest.fixture
async def db(mini: Any, store: Store, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """ASKER was revoked by 1.0.0, which ended nothing: no row says their access is being ended."""
    mini["db"] = db = await world()
    monkeypatch.setattr(leftover_access, "async_session_maker", leftover_access.identities.async_session_maker)
    await _status(db, ASKER, "revoked", {"status": "revoked"})
    store.key("backup-bot", "lab", "alone")
    store.key("empty")
    store.key("ended", "lab", is_revoked=True)
    store.key("somebody-else", "lab", by=RUNNER)
    store.certificate("laptop", "lab")
    store.certificate("expired", "lab", expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    return db


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list:
    seen: list = []

    async def security_event(action: str, **fields: Any) -> str:
        seen.append((action, fields.get("actor_user_id"), fields.get("details")))
        return "evt"

    monkeypatch.setattr(leftover_access, "security_event", security_event)
    monkeypatch.setattr("app.editions.mini.issued_certificates.security_event", security_event)
    return seen


async def _status(db: Any, email: str, status: str, details: Dict[str, Any]) -> None:
    (await identity(db, email)).status = status
    action = "identity.delete" if status == "deleted" else "identity.revoke"
    await db.execute(text("INSERT INTO audit_log (action, target_id, details) VALUES (:a, :t, :d)"),
                     {"a": action, "t": uuid_of(email), "d": json.dumps({"email": email.lower(), **details})})
    await db.commit()


async def _endings(db: Any) -> list:
    return [(row.user_email, row.cluster_id, row.organization_id, row.requested_by, row.state)
            for row in (await db.execute(select(AccessEnding))).scalars()]


async def test_it_names_what_still_works_and_whose_it_is(db: Any) -> None:
    (one,) = (await leftover_access.find()).operators
    assert (one.email, one.status, one.keys, one.certificates) == (
        GONE, "revoked", ["backup-bot name", "empty name"], ["laptop (cluster lab)"])


async def test_somebody_who_can_sign_in_is_not_listed(db: Any) -> None:
    (await identity(db, ASKER)).status = "active"
    await db.commit()
    assert (await leftover_access.find()).operators == []


async def test_a_key_handed_to_somebody_else_is_no_longer_theirs(db: Any, store: Store) -> None:  # noqa: F811
    for key in ("backup-bot", "empty"):
        store.records[f"{KEYS}/{key}/metadata"]["secret_shown_to"] = ADMIN
    (one,) = (await leftover_access.find()).operators
    assert one.keys == [] and one.certificates == ["laptop (cluster lab)"]


async def test_the_key_store_is_not_read_when_everybody_can_sign_in(db: Any, monkeypatch: Any) -> None:
    (await identity(db, ASKER)).status = "active"
    await db.commit()
    monkeypatch.setattr(ended_access, "_read_stores", lambda: pytest.fail("read the key store"))
    assert (await leftover_access.find()).operators == []


@pytest.mark.parametrize("state, shown", [(WAITING, []), (KEPT, []), (DONE, [GONE])])
async def test_an_ending_that_is_under_way_is_not_left_over(db: Any, state: str, shown: list) -> None:
    db.add(AccessEnding(cluster_id=EVERYTHING, user_email=GONE, requested_by=ADMIN, state=state,
                        requested_at=datetime.now(timezone.utc), attempts=0))
    await db.commit()
    assert [one.email for one in (await leftover_access.find()).operators] == shown


async def test_it_names_the_operators_whose_certificate_they_issued(db: Any) -> None:
    await issued(db, TENANT, ASKER, "a1" * 32)
    (one,) = (await leftover_access.find()).operators
    assert one.issued == [TENANT.lower()]


async def test_a_choice_made_since_the_update_is_not_asked_again(db: Any) -> None:
    await issued(db, TENANT, STRANGER, "a1" * 32)
    await _status(db, STRANGER, "revoked", {"status": "revoked", "issued_certificates": {"ended": 0, "left": 1}})
    assert [one.email for one in (await leftover_access.find()).operators] == [GONE]


async def test_ending_records_the_whole_person_and_who_did_it(db: Any, recorded: list) -> None:
    await issued(db, TENANT, ASKER, "a1" * 32)
    assert await leftover_access.end(ASKER.upper()) == 0
    assert await _endings(db) == [(GONE, EVERYTHING, None, "host-recovery", WAITING)]
    assert recorded == [("identity.end_access", "host-recovery", {"email": GONE})]
    # Others sign in with these, so they end only when asked for by name.
    assert "a1" * 32 in await active(db, TENANT)
    assert (await leftover_access.find()).operators == []


async def test_their_keys_end_and_nobody_elses(db: Any, recorded: list, store: Store) -> None:  # noqa: F811
    await leftover_access.end(ASKER)
    (await db.execute(select(AccessEnding))).scalar_one().next_attempt_at = datetime.now(timezone.utc)
    await db.commit()
    for _ in range(3):
        for row in (await db.execute(select(AccessEnding).where(AccessEnding.state != DONE))).scalars():
            row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
        await ended_access.sweep(leftover_access.async_session_maker)
    assert store.revoked("backup-bot") and store.revoked("empty")
    assert not store.revoked("somebody-else") and store.opens("somebody-else") == ["lab"]
    assert "laptop" not in store.on_the_cluster


async def test_the_certificates_they_issued_end_when_asked(db: Any, recorded: list) -> None:
    await issued(db, TENANT, ASKER, "a1" * 32)
    assert await leftover_access.end(ASKER, issued_certificates=True) == 1
    assert "a1" * 32 not in await active(db, TENANT)
    assert recorded[-1] == ("identity.end_access", "host-recovery",
                            {"email": GONE, "issued_certificates": {"ended": 1, "left": 0}})


async def test_it_never_locks_every_administrator_out(db: Any, recorded: list) -> None:
    await db.execute(text("UPDATE local_identity_certificates SET status = 'revoked' WHERE identity_id IN "
                          "(SELECT id FROM local_identities WHERE role = 'admin')"))
    await db.commit()
    await issued(db, ADMIN, ASKER, "a1" * 32)
    with pytest.raises(leftover_access.Refused, match="No Administrator could sign in"):
        await leftover_access.end(ASKER, issued_certificates=True)
    assert "a1" * 32 in await active(db, ADMIN) and await _endings(db) == []


@pytest.mark.parametrize("email, why", [(RUNNER, "can still sign in"), ("nobody@example.test", "no operator")])
async def test_it_ends_nothing_of_somebody_else(db: Any, recorded: list, email: str, why: str) -> None:
    with pytest.raises(leftover_access.Refused, match=why):
        await leftover_access.end(email)
    assert await _endings(db) == [] and recorded == []


async def _run(*words: str) -> int:
    return await cli.revoked_access(cli.parse(["revoked-access", *words]))


async def test_the_command_lists_and_ends(db: Any, recorded: list, capsys: Any) -> None:
    await issued(db, TENANT, ASKER, "a1" * 32)
    assert await _run() == 0
    listed = capsys.readouterr().out
    for word in (GONE, "backup-bot name", "laptop (cluster lab)", TENANT.lower(), "--end", "--end-all"):
        assert word in listed
    assert await _run("--summary") == 0
    assert capsys.readouterr().out == "2 API keys and 1 cluster certificate of 1 revoked operator still work\n"
    assert await _run("--end-all") == 0
    assert GONE in capsys.readouterr().out
    assert await _run() == 0
    assert "Nothing" in capsys.readouterr().out
    assert await _run("--summary") == 0
    assert capsys.readouterr().out == ""


async def test_a_name_cannot_write_to_the_terminal_of_root(db: Any, store: Store, capsys: Any) -> None:  # noqa: F811
    """Whoever made the key chose its name, and an escape sequence in it could hide a line of the list."""
    path = next(path for path in store.records if "backup-bot" in path)
    store.records[path]["name"] = "ci\x1b[2K\x1b[1A\r\nnobody@example.test (revoked)\u202e"
    assert await _run() == 0
    listed = capsys.readouterr().out
    assert "ci?[2K?[1A??nobody@example.test (revoked)?" in listed
    assert not [c for c in listed if not c.isprintable() and c != "\n"]


async def test_the_command_says_when_the_key_store_does_not_answer(db: Any, store: Store, capsys: Any) -> None:  # noqa: F811
    store.down = True
    assert await _run() == 1
    assert "sealed or does not answer" in capsys.readouterr().err


async def test_a_partly_read_store_is_not_called_complete(db: Any, store: Store, capsys: Any) -> None:  # noqa: F811
    store.unreadable = "backup-bot"
    assert (await leftover_access.find()).complete is False
    await _run()
    assert "could not be read" in capsys.readouterr().out


def _identity_check(**state: Any) -> Any:
    housekeeping.STATE.clear()
    housekeeping.STATE.update({"collected_at": time.time(), "usable_admins": 2, "active_operators": 3, **state})
    return health_checks.identity_check(CheckContext(settings=None, store=None, now=time.time()))


@pytest.fixture(autouse=True)
def _state() -> Any:
    before = dict(housekeeping.STATE)
    yield
    housekeeping.STATE.clear()
    housekeeping.STATE.update(before)


async def test_host_health_warns_with_the_count(db: Any) -> None:
    quiet = _identity_check(left_over=None)
    assert quiet.status == "ok"
    await housekeeping.look_for_leftovers()
    told = _identity_check(left_over=housekeeping.STATE["left_over"])
    assert (told.status, told.severity) == ("degraded", "warning")
    assert "2 API keys and 1 cluster certificate of 1 revoked operator still work" in told.summary
    assert "revoked-access" in told.remediation


async def test_host_health_keeps_the_worse_news(db: Any) -> None:
    told = _identity_check(usable_admins=0, left_over="2 API keys of 1 revoked operator still work")
    assert (told.status, told.severity) == ("down", "critical")
    assert any("2 API keys" in advisory for advisory in told.advisories)


async def test_a_sealed_key_store_leaves_the_last_answer(db: Any, store: Store) -> None:  # noqa: F811
    await housekeeping.look_for_leftovers()
    before = housekeeping.STATE["left_over"]
    store.down = True
    with pytest.raises(Exception):
        await housekeeping.look_for_leftovers()
    assert housekeeping.STATE["left_over"] == before
