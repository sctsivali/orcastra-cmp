"""An API key id Vault does not hold is a client mistake, logged as WARNING rather than ERROR.

The request is answered 401 (or 404 on an admin route), the same as a wrong secret, and nothing on
the server is broken. Logged at ERROR, every typo or probe with a made-up key id pages whoever
alerts on ERROR. A Vault that cannot serve the read is a real outage and stays at ERROR, as does any
other failure the read did not expect.
"""

import logging

import pytest
import requests
from fastapi import HTTPException

from app.core.vault_client import VaultClientError
from app.routers import integrations

KEY_ID = "oak_" + "0" * 32  # the shape of a key id, never a real one


class _Vault:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def vault_read(self, path: str, use_cache: bool = True):
        raise self.error


def _read(error: Exception, caplog) -> HTTPException:
    caplog.set_level(logging.INFO, logger=integrations.logger.name)
    with pytest.raises(HTTPException) as caught:
        integrations.get_api_key_from_vault(_Vault(error), KEY_ID, use_cache=False)
    return caught.value


def _records(caplog, level: int):
    return [r for r in caplog.records if r.name == integrations.logger.name and r.levelno == level]


def test_an_unknown_key_id_is_a_warning_naming_the_key(caplog):
    refusal = _read(VaultClientError("Vault read failed: 404 Client Error", status_code=404), caplog)

    assert refusal.status_code == 404
    assert _records(caplog, logging.ERROR) == []
    warnings = _records(caplog, logging.WARNING)
    assert len(warnings) == 1 and KEY_ID in warnings[0].getMessage()


def test_a_404_raised_as_an_http_error_is_also_only_a_warning(caplog):
    refusal = _read(HTTPException(status_code=404, detail="not found"), caplog)

    assert refusal.status_code == 404
    assert _records(caplog, logging.ERROR) == []


@pytest.mark.parametrize(
    "error",
    [
        VaultClientError("Vault is sealed", status_code=503),
        VaultClientError("Vault read failed", status_code=500),
    ],
    ids=["sealed", "server-error"],
)
def test_a_vault_that_cannot_serve_the_read_stays_an_error_and_a_503(error, caplog):
    refusal = _read(error, caplog)

    assert refusal.status_code == 503
    assert len(_records(caplog, logging.ERROR)) == 1


def test_a_vault_that_never_answered_stays_an_error_and_a_503(caplog):
    error = VaultClientError("Vault unreachable")
    error.__cause__ = requests.ConnectionError("connection refused")

    refusal = _read(error, caplog)

    assert refusal.status_code == 503
    assert len(_records(caplog, logging.ERROR)) == 1


def test_an_unexpected_failure_stays_an_error(caplog):
    refusal = _read(ValueError("malformed document"), caplog)

    assert refusal.status_code == 404
    assert len(_records(caplog, logging.ERROR)) == 1


class _ListingVault:
    """Lists two keys; the metadata of one has gone away since the LIST."""

    vault_addr = "http://vault.test"
    headers: dict = {}

    def __init__(self) -> None:
        class _Session:
            def request(self, method, url, headers=None, timeout=None):
                class _Response:
                    status_code = 200

                    def raise_for_status(self):
                        return None

                    def json(self):
                        return {"data": {"keys": ["oak_kept/", "oak_gone/"]}}

                return _Response()

        self.session = _Session()

    def vault_read(self, path: str, use_cache: bool = True):
        if "/oak_gone/" in path:
            raise VaultClientError("Vault read failed: 404 Client Error", status_code=404)
        return {"id": "oak_kept"}


def test_a_key_that_went_away_during_a_listing_is_skipped_with_a_warning(caplog):
    caplog.set_level(logging.INFO, logger=integrations.logger.name)

    listed = integrations.list_api_keys_from_vault(_ListingVault())

    assert [row["id"] for row in listed] == ["oak_kept"]
    assert _records(caplog, logging.ERROR) == []
    assert any("oak_gone" in r.getMessage() for r in _records(caplog, logging.WARNING))


def test_a_key_whose_secret_is_missing_stays_an_error(caplog):
    # Metadata without its secret is a broken key document, not an unknown id.
    class _HalfMinted:
        def vault_read(self, path: str, use_cache: bool = True):
            if path.endswith("/metadata"):
                return {"id": "oak_half", "is_active": True}
            raise VaultClientError("Vault read failed: 404 Client Error", status_code=404)

    caplog.set_level(logging.INFO, logger=integrations.logger.name)
    with pytest.raises(HTTPException) as caught:
        integrations.get_api_key_from_vault(_HalfMinted(), "oak_half", use_cache=False)

    assert caught.value.status_code == 404
    assert _records(caplog, logging.ERROR)
