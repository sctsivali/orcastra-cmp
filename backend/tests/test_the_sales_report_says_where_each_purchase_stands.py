"""The read-only report an operator runs before the upgrade that stops counting ended purchases.

It runs inside an older backend, so it carries the rule itself; the last test keeps the two equal.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

from app.core import sale_term
from app.models.db_models import Organization, OrganizationMember, OrganizationOwnerKey
from tests.test_an_ended_sale_stops_holding_the_cluster import CLUSTER, OVER, RETENTION, RUNNING, SOLD, _buy, _world
from tests.test_key_reports_go_on_past_an_unreadable_key_record import _script

GOOD = {"name": "hub", "is_active": True, "is_revoked": False, "expires_at": None}


class Gone(Exception):
    status_code = 404


async def _report(monkeypatch: Any, capsys: Any, db: Any, keys: Dict[str, Any], enforced: bool = True) -> str:
    from app.core import database
    from app.routers import integrations
    from app.services import key_grant_hygiene

    @asynccontextmanager
    async def _session():
        yield db

    def _read(_client: Any, key_id: str) -> Dict[str, Any]:
        answer = keys.get(key_id, Gone())
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(database, "async_session_maker", _session)
    monkeypatch.setattr(integrations, "get_vault_integrations_client", lambda: object())
    monkeypatch.setattr(key_grant_hygiene, "read_key_metadata", _read)
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(tenant_term_enforcement_enabled=enforced))
    assert await _script("report_ended_sales").run() == 0
    return capsys.readouterr().out


async def _sold(term: Optional[tuple], *owners: str) -> Any:
    db = await _world(term)
    org = await db.get(Organization, SOLD)
    org.api_key_id = owners[0] if owners else None
    db.add_all([OrganizationOwnerKey(organization_id=SOLD, api_key_id=key, added_via="claim") for key in owners[1:]])
    await db.commit()
    return db


@pytest.mark.parametrize("term,says", [(RUNNING, "active"), (RETENTION, "retention"), (OVER, "ended"), (None, "ended")])
async def test_each_purchase_says_where_it_stands(monkeypatch, capsys, term, says) -> None:
    out = await _report(monkeypatch, capsys, await _sold(term, "oak_hub"), {"oak_hub": GOOD})
    assert f"1 purchase(s): {says} 1" in out and f"org-{SOLD}" in out


@pytest.mark.parametrize("keys,owners,says", [
    ({}, ("oak_hub",), "suspect 1"),
    ({"oak_hub": {**GOOD, "is_revoked": True}}, ("oak_hub",), "suspect 1"),
    ({}, (), "suspect 1"),
    ({"oak_two": GOOD}, ("oak_hub", "oak_two"), "active 1"),
    ({"oak_hub": RuntimeError("sealed")}, ("oak_hub",), "unread 1"),
    ({"oak_hub": RuntimeError("sealed"), "oak_two": GOOD}, ("oak_hub", "oak_two"), "active 1"),
])
async def test_a_running_sale_nobody_can_end_is_suspect(monkeypatch, capsys, keys, owners, says) -> None:
    out = await _report(monkeypatch, capsys, await _sold(RUNNING, *owners), keys)
    assert says in out


async def test_an_ended_purchase_with_a_dead_key_is_simply_ended(monkeypatch, capsys) -> None:
    out = await _report(monkeypatch, capsys, await _sold(OVER, "oak_gone"), {})
    assert "ended 1" in out and "suspect" not in out and "Administrator" not in out


async def test_an_old_administrators_bind_is_pointed_out(monkeypatch, capsys) -> None:
    db = await _sold(None, "oak_hub")
    db.add(OrganizationMember(organization_id=SOLD, user_email="lead@example.test", role="partner"))
    await db.commit()
    out = await _report(monkeypatch, capsys, db, {"oak_hub": GOOD})
    assert "may be an Administrator's bind" in out
    assert "example.test" not in out, "no address is printed"


async def test_a_registered_or_granted_binding_is_not_listed(monkeypatch, capsys) -> None:
    db = await _world(RUNNING, stamp={"granted_by": "ops@example.test"})
    assert (await _report(monkeypatch, capsys, db, {})).startswith("0 purchase(s)\n")


async def test_the_report_and_the_rule_agree(monkeypatch, capsys) -> None:
    now = datetime.now(timezone.utc)
    report = _script("report_ended_sales")
    moments = [None, now - timedelta(days=2), now + timedelta(days=2)]
    names = {"active": "active", "read_only": "retention", "ended": "ended"}
    for term in moments:
        for access in moments:
            for other in ([], [(None, now - timedelta(days=9))]):
                terms = [(term, access), *other]
                assert report._phase(terms, now, True) == names[sale_term.sale_phase(terms, now)], terms
    assert report._phase([], now, True) == "ended"


async def test_terms_not_enforced_keep_a_purchase_running(monkeypatch, capsys) -> None:
    db = await _sold(OVER, "oak_hub")
    out = await _report(monkeypatch, capsys, db, {"oak_hub": GOOD}, enforced=False)
    assert "active 1" in out and "not enforced" in out
    db = await _sold(None, "oak_hub")
    await _buy(db, SOLD, source="local")
    out = await _report(monkeypatch, capsys, db, {"oak_hub": GOOD}, enforced=False)
    assert "active 1" in out
    assert (SOLD, CLUSTER) not in await sale_term.ended_purchases(db, {CLUSTER})
