"""Deleting an integration key with no external user mappings is not a Vault failure.

Vault answers a LIST of a folder with no entries 404. The key delete listed the key's `users`
folder through vault_list, which logs that 404 as an error and audits a failed vault.kv.list, so
every ordinary key deletion left a false failure in the audit trail (on Mini, in the hash chain).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

from app.routers import integrations

BASE = f"secret/metadata/{integrations.VAULT_INTEGRATIONS_PATH}/api_keys/oak_x"


class _Vault:
    vault_addr = "http://vault.test:8200"
    headers: dict = {}

    def __init__(self, status: int, keys: List[str] = ()) -> None:
        self.calls: List[str] = []

        def request(method: str, url: str, **_: Any) -> Any:
            self.calls.append(f"{method} {url}")

            def raise_for_status() -> None:
                if status >= 400:
                    raise RuntimeError(f"HTTP {status}")

            return SimpleNamespace(status_code=status, json=lambda: {"data": {"keys": list(keys)}},
                                   raise_for_status=raise_for_status)

        self.session = SimpleNamespace(request=request)

    def vault_list(self, path: str, use_cache: bool = True) -> list:
        raise AssertionError("vault_list logs a 404 as an error and audits a failure")


def test_a_key_without_users_lists_nothing_and_records_no_failure() -> None:
    vault = _Vault(404)
    assert integrations.api_key_vault_records(vault, "oak_x") == [f"{BASE}/secret", f"{BASE}/metadata"]
    assert vault.calls == [f"LIST http://vault.test:8200/v1/{BASE}/users"]


def test_a_key_with_users_has_each_mapping_removed_first() -> None:
    vault = _Vault(200, ["u-1/", "u-2"])
    assert integrations.api_key_vault_records(vault, "oak_x") == [
        f"{BASE}/users/u-1", f"{BASE}/users/u-2", f"{BASE}/secret", f"{BASE}/metadata",
    ]


def test_an_unreadable_users_folder_still_deletes_the_key_itself() -> None:
    assert integrations.api_key_vault_records(_Vault(503), "oak_x") == [f"{BASE}/secret", f"{BASE}/metadata"]
