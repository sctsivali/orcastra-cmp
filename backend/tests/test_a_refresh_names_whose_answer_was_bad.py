"""Refreshing organizations says whether the key, Vault or the external app was at fault.

A key without a stored secret is the caller's to fix (409). A list the external app sent in a shape
the dashboard cannot read is that app's fault (502), and nothing from it is saved.
"""

import httpx
import pytest
from fastapi import HTTPException

from app.core.vault_client import VaultClientError
from app.routers import integrations
from tests._callback_fakes import answer_callbacks
from tests.test_a_callback_url_belongs_to_the_secret_that_set_it import HUB, _refresh, _sync
from tests.test_an_api_key_secret_rotates_in_place import BASE, KEY, world  # noqa: F401


async def _with_a_callback(world, monkeypatch, body):  # noqa: F811
    validated = await integrations.validate_api_key(KEY, world["old"])
    await _sync(validated, HUB, world["old"])
    answer_callbacks(monkeypatch, lambda _request: httpx.Response(200, json=body))


@pytest.mark.parametrize("rows", [
    [{"id": "ext-1"}],
    ["ext-1"],
    [{"id": "ext-1", "name": "One", "slug": "one"}, None],
    {"id": "ext-1"},
])
async def test_an_unreadable_organization_list_is_the_apps_fault(world, monkeypatch, rows):  # noqa: F811
    saved = []

    async def save(*args, **_k):
        saved.append(args)

    await _with_a_callback(world, monkeypatch, {"organizations": rows})
    monkeypatch.setattr(integrations, "_upsert_synced_organizations", save)
    with pytest.raises(HTTPException) as caught:
        await _refresh(monkeypatch)

    assert caught.value.status_code == 502
    assert saved == []


async def test_a_key_without_a_stored_secret_is_the_callers_to_fix(world, monkeypatch):  # noqa: F811
    await _with_a_callback(world, monkeypatch, {"organizations": []})
    read = world["vault"].vault_read

    def missing(path, *args, **kwargs):
        if path == f"{BASE}/secret":
            raise VaultClientError("Vault read failed", status_code=404)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(world["vault"], "vault_read", missing)
    with pytest.raises(HTTPException) as caught:
        await _refresh(monkeypatch)

    assert caught.value.status_code == 409
    assert caught.value.detail["error"] == "key_secret_missing"
