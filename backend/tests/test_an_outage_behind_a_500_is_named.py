"""A 500 means this service broke. An outage behind it is answered as the outage it is.

Many routes turn every exception into a 500, and some raise nothing at all of their own. The
handlers in main.py look behind both: a cluster that ran past its wall is 504, a full worker pool,
an unreachable cluster, an unreadable Vault or a full local disk is 503, and only a real fault stays
500. The text never carries an address, a path or a driver's words.
"""

import pytest
import requests
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.core.vault_client import VaultClientError
from app.services.lxd.exceptions import LXDConnectionError, LXDLocalStorageError, LXDOperationError
from app.services.lxd_cert_manager import LXDCertManagerError


def _vault(status):
    return VaultClientError("Vault read failed: http://10.0.0.9:8200/v1/secret/data/x", status_code=status)


def _vault_unreached():
    try:
        try:
            raise requests.exceptions.ConnectionError("HTTPConnectionPool(host='10.0.0.9')")
        except requests.exceptions.ConnectionError as e:
            raise VaultClientError(f"Vault read failed: {e}")
    except VaultClientError as e:
        return e


def _wrapped(inner):
    """The certificate manager's error, raised while handling Vault's."""
    try:
        try:
            raise inner
        except VaultClientError as e:
            raise LXDCertManagerError(f"Could not retrieve cluster info: {e}")
    except LXDCertManagerError as e:
        return e


OUTAGES = {
    "slow": (lambda: BlockingTimeout("projects.list[10.0.0.9]", 15), 504),
    "busy": (lambda: BlockingPoolFull("projects.list", 32), 503),
    "unreachable": (lambda: LXDConnectionError("Could not connect to nuc1"), 503),
    "vault-sealed": (lambda: _vault(503), 503),
    "vault-unreached": (_vault_unreached, 503),
    "vault-behind-the-manager": (lambda: _wrapped(_vault(503)), 503),
    "disk": (lambda: LXDLocalStorageError("[Errno 28] No space left on device: '/tmp/x'"), 503),
    "wire": (lambda: requests.exceptions.ConnectionError("HTTPSConnectionPool(host='10.0.0.9')"), 503),
}
FAULTS = {
    "bug": lambda: ValueError("a bug at /app/x.py"),
    "vault-404": lambda: _vault(404),
    "vault-404-behind-the-manager": lambda: _wrapped(_vault(404)),
    # A path the client itself refused (an empty or dot segment) reached no server.
    "vault-refused-path": lambda: VaultClientError("Vault path refused"),
    "lxd-refusal": lambda: LXDOperationError("Could not do it"),
}


@pytest.fixture(scope="module")
def client():
    from app.main import create_app

    app = create_app()
    makers = {**{k: v[0] for k, v in OUTAGES.items()}, **FAULTS}

    @app.api_route("/__qa_wrapped/{name}", methods=["GET", "POST"])
    async def wrapped(name: str):
        try:
            raise makers[name]()
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.api_route("/__qa_bare/{name}", methods=["GET", "POST"])
    async def bare(name: str):
        raise makers[name]()

    @app.get("/__qa_refusal/{status}")
    async def refusal(status: int):
        """A route whose broad handler also catches the refusal raised inside it."""
        try:
            raise HTTPException(status_code=status, detail="Instance name '..' is not valid", headers={"X-Why": "name"})
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/__qa_hidden/{name}")
    async def hidden(name: str):
        try:
            raise makers[name]()
        except Exception:
            raise HTTPException(status_code=500, detail="x") from None

    return TestClient(app, raise_server_exceptions=False)


def _text(response) -> str:
    detail = response.json()["detail"]
    return detail["message"] if isinstance(detail, dict) else detail


@pytest.mark.parametrize("door", ["wrapped", "bare"])
@pytest.mark.parametrize("name", OUTAGES)
def test_an_outage_keeps_its_meaning(client, door, name):
    response = client.get(f"/__qa_{door}/{name}")

    assert response.status_code == OUTAGES[name][1], response.text
    for secret in ("10.0.0.9", "8200", "/v1/", "/tmp", "secret/", "HTTPConnectionPool"):
        assert secret not in response.text


@pytest.mark.parametrize("name", ["vault-sealed", "vault-unreached", "vault-behind-the-manager"])
def test_an_unreadable_vault_carries_the_code_the_console_reads(client, name):
    response = client.get(f"/__qa_wrapped/{name}")

    assert response.json()["detail"]["error"] == "vault_unavailable"
    assert response.headers["Retry-After"]
    assert response.headers["Cache-Control"] == "no-store"


def test_a_full_pool_says_when_to_come_back(client):
    response = client.get("/__qa_wrapped/busy")

    assert response.headers["Retry-After"] == "5"
    assert "busy" in _text(response)


def test_an_unreachable_cluster_is_named(client):
    assert "nuc1" in _text(client.get("/__qa_wrapped/unreachable"))


def test_a_write_that_may_have_landed_is_not_told_to_simply_repeat(client):
    read = _text(client.get("/__qa_wrapped/slow"))
    write = _text(client.post("/__qa_wrapped/slow"))

    assert "Try again shortly" in read
    assert "Try again shortly" not in write
    assert "before" in write and "again" in write


@pytest.mark.parametrize("door", ["wrapped", "bare"])
@pytest.mark.parametrize("name", FAULTS)
def test_a_fault_stays_a_500_with_a_reference(client, door, name):
    response = client.get(f"/__qa_{door}/{name}")

    assert response.status_code == 500
    if door == "wrapped" or "vault" in name:
        assert response.json()["reference"]
        assert "/app" not in response.text


def test_a_cause_the_route_chose_to_hide_stays_hidden(client):
    assert client.get("/__qa_hidden/slow").status_code == 500


def test_the_full_text_reaches_the_log(client, caplog):
    client.get("/__qa_bare/vault-404")

    assert "http://10.0.0.9:8200" in caplog.text


@pytest.mark.parametrize("status", [400, 403, 404, 409, 503])
def test_a_refusal_caught_by_the_routes_own_broad_handler_is_still_that_refusal(client, status):
    response = client.get(f"/__qa_refusal/{status}")

    assert response.status_code == status
    assert response.json()["detail"] == "Instance name '..' is not valid"
    assert response.headers["X-Why"] == "name"


def test_a_500_raised_while_handling_a_500_stays_one(client):
    assert client.get("/__qa_refusal/500").status_code == 500


@pytest.mark.parametrize("defect", [TypeError("x"), KeyError("x"), AttributeError("x")])
def test_a_mistake_made_while_handling_an_outage_is_not_the_outage(defect):
    from app.core.outage import cause_of

    try:
        try:
            raise LXDConnectionError("Could not connect to nuc1")
        except LXDConnectionError:
            raise defect
    except Exception as e:
        assert cause_of(e) is None
        assert cause_of(HTTPException(status_code=500)) is None
