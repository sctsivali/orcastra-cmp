"""A Vault read that keeps failing is recorded once, then hourly, then once when it works again.

Every cluster's record is read by several loops that retry within seconds. Recorded one by one, an
hour with Vault sealed wrote thousands of high severity rows and hid the ones a person caused.
"""

from types import SimpleNamespace

from datetime import datetime, timedelta, timezone

import pytest
import requests

from app.core import request_context, vault_client, vault_failures
from app.core.request_context import RequestContext

PATHS = [f"secret/data/clusters/qa-{n}/metadata" for n in range(3)]


class _Vault:
    """Vault behind the client: sealed until `sealed` is cleared, then an empty document."""

    def __init__(self) -> None:
        self.status = 503
        self.headers: dict = {}

    def _answer(self):
        response = requests.Response()
        response.status_code = self.status
        response._content = b'{"data": {"data": {}, "metadata": {"version": 1}, "keys": []}}'
        response.raw = SimpleNamespace(close=lambda: None)
        response.url = "http://vault.invalid/v1/secret"
        return response

    def get(self, *args, **kwargs):
        return self._answer()

    request = post = delete = get


@pytest.fixture
def vault(monkeypatch):
    return _Vault()


@pytest.fixture
def rows(monkeypatch):
    recorded = []
    monkeypatch.setattr(vault_client, "_audit_logger", SimpleNamespace(
        log_activity=lambda **row: recorded.append(row)))
    monkeypatch.setattr(vault_client, "get_cache", lambda: None)
    vault_failures.reset()
    yield recorded
    vault_failures.reset()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(vault_failures.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def client(vault):
    made = vault_client.VaultClient.__new__(vault_client.VaultClient)
    made.vault_addr = "http://vault.invalid"
    made.vault_token = "t"
    made.headers = {}
    made.session = vault
    return made


def _read(client, path):
    try:
        client.vault_read(path)
    except vault_client.VaultClientError:
        pass


def _as(method, user_id=None):
    request_context.set_request_context(RequestContext(method=method, user_id=user_id))


@pytest.fixture(autouse=True)
def _no_request():
    request_context._request_context.set(None)
    yield
    request_context._request_context.set(None)


def test_an_hour_sealed_writes_one_row_per_path_and_one_summary(client, vault, rows, clock):
    for _ in range(361):
        for path in PATHS:
            _read(client, path)
        clock[0] += 10

    failures = [r for r in rows if r["result"] == "failure"]
    assert len(failures) == 2 * len(PATHS)
    summary = failures[-1]["details"]
    assert summary["failures"] == 361
    assert summary["left_out"] == 359
    assert summary["failing_since"]


def test_the_first_read_that_works_says_how_long_it_failed(client, vault, rows, clock):
    for _ in range(5):
        _read(client, PATHS[0])
    vault.status = 200
    _read(client, PATHS[0])
    _read(client, PATHS[0])

    worked = [r for r in rows if r["result"] == "success"]
    assert worked[0]["details"]["recovered"] is True
    assert worked[0]["details"]["failures"] == 5
    assert "recovered" not in worked[1]["details"]


def test_a_new_outage_after_a_recovery_is_recorded_again(client, vault, rows, clock):
    _read(client, PATHS[0])
    vault.status = 200
    _read(client, PATHS[0])
    vault.status = 503
    _read(client, PATHS[0])

    assert [r["result"] for r in rows] == ["failure", "success", "failure"]


def test_another_cause_on_the_same_path_is_its_own_row(client, vault, rows, clock):
    _read(client, PATHS[0])
    vault.status = 403
    _read(client, PATHS[0])

    assert len(rows) == 2


def test_a_persons_failed_page_is_recorded_under_their_name(client, vault, rows, clock):
    """The loops failed first: the person's own first failure is still written."""
    _read(client, PATHS[0])
    _as("GET", "ops@example.test")
    _read(client, PATHS[0])
    _read(client, PATHS[0])
    _as("GET", "other@example.test")
    _read(client, PATHS[0])

    assert len(rows) == 3


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_request_that_changes_something_is_recorded_every_time(client, vault, rows, clock, method):
    _as(method, "ops@example.test")
    for _ in range(3):
        _read(client, PATHS[0])

    assert len(rows) == 3


def test_every_failed_write_is_recorded(client, vault, rows, clock):
    for _ in range(3):
        with pytest.raises(vault_client.VaultClientError):
            client.vault_kv_put(PATHS[0], {"a": 1})

    assert [r["action"] for r in rows] == ["vault.kv.put"] * 3


def test_a_registry_list_that_keeps_failing_is_collapsed_too(client, vault, rows, clock):
    for _ in range(4):
        with pytest.raises(vault_client.VaultClientError):
            client.vault_list("secret/metadata/clusters")

    vault.status = 403
    with pytest.raises(vault_client.VaultClientError):
        client.vault_list("secret/metadata/clusters")

    # One for the sealed Vault, one for the refused token.
    assert len([r for r in rows if r["result"] == "failure"]) == 2


def test_the_memo_is_bounded_and_reports_what_it_forgets(client, vault, rows, clock, monkeypatch, caplog):
    monkeypatch.setattr(vault_failures, "MAX_TRACKED", 2)
    for path in PATHS:
        _read(client, path)
        _read(client, path)

    assert len(vault_failures._runs) == 2
    assert "failed 1 more times" in caplog.text


def test_a_cause_that_comes_back_is_on_record_again(client, vault, rows, clock):
    """Refused, unreachable, refused again: the last row must say what is wrong now."""
    _read(client, PATHS[0])
    vault.status = 403
    clock[0] += 120
    _read(client, PATHS[0])
    vault.status = 503
    clock[0] += 120
    _read(client, PATHS[0])
    assert len(rows) == 3


def test_causes_that_alternate_quickly_do_not_flood_the_log(client, vault, rows, clock):
    for n in range(40):
        vault.status = 503 if n % 2 else 403
        clock[0] += 5
        _read(client, PATHS[0])
    assert len(rows) <= 9


def test_a_restart_during_an_outage_records_what_was_left_out(client, vault, rows, clock):
    for _ in range(5):
        _read(client, PATHS[0])
    vault_client.flush_failed_reads()
    assert len(rows) == 2
    assert rows[-1]["details"]["left_out"] == 4 and rows[-1]["details"]["dashboard_stopped"] is True
    assert "until the dashboard stopped" in rows[-1]["error_message"]
    vault_client.flush_failed_reads()
    assert len(rows) == 2, "nothing is left to report twice"


def test_a_failure_that_ended_long_before_the_restart_is_not_called_lasting(client, vault, rows, clock):
    """A removed cluster's record is read twice more and then never again."""
    for _ in range(3):
        _read(client, PATHS[0])
    clock[0] += 30 * 24 * 3600
    vault_client.flush_failed_reads()
    assert rows[-1]["details"]["left_out"] == 2
    assert "until the dashboard stopped" not in rows[-1]["error_message"]
    ended = datetime.fromisoformat(rows[-1]["details"]["last_failure"])
    assert datetime.now(timezone.utc) - ended > timedelta(days=29)
