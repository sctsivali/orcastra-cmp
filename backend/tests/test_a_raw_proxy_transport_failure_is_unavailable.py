"""A raw-proxy call whose connection to the cluster fails answers 503, not 500.

500 tells an integrator that Orcastra broke. A cluster that refused the connection or dropped it
is a passing condition of that cluster, which the handler's own connect check, the shared
transport mapping (core/lxd_errors.py) and the example add-on all call 503; a slow one is 504.
The integrator reads the envelope's `status_code` and `error`, and OrcaHub passes `error` on as
the reason, so the text names the cluster by its id and never by the address and port the
transport exception embeds. The full exception stays in this service's log, at WARNING and
without a traceback, because nothing in this service failed.

A write whose connection broke, or whose answer timed out, may still have reached the daemon:
the answer says so and the cached lists are cleared, as on every other write path. Every call
leaves one audit record, the failed ones included.
"""

import logging
from typing import Any, Dict, List

import pytest
import requests

from app.core.blocking import BlockingPoolFull
from app.routers import integrations
from app.services.lxd import health
from tests._raw_proxy_fakes import CLUSTER_ID, WILDCARD, _clean_breaker, call_raw_proxy, fence_calls  # noqa: F401

NETWORKS = "/1.0/networks"
ADDRESS = "cluster-a.example.test"


class RaisingSession:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def _raise(self, url: str, **kwargs: Any) -> requests.Response:
        raise self.error

    get = post = put = patch = delete = _raise


def _connection_aborted() -> Exception:
    """The text the pooled session produced on dev when a cluster dropped the connection."""
    return requests.exceptions.ConnectionError(
        f"HTTPSConnectionPool(host='{ADDRESS}', port=8443): Max retries exceeded with url: "
        "/1.0/resources (Caused by ProtocolError('Connection aborted.', "
        "RemoteDisconnected('Remote end closed connection without response')))"
    )


def _connection_refused() -> Exception:
    return requests.exceptions.ConnectionError(
        f"HTTPSConnectionPool(host='{ADDRESS}', port=8443): Max retries exceeded with url: "
        "/1.0/networks (Caused by NewConnectionError('Failed to establish a new connection: "
        "[Errno 111] Connection refused'))"
    )


def _read_timeout() -> Exception:
    return requests.exceptions.ReadTimeout(
        f"HTTPSConnectionPool(host='{ADDRESS}', port=8443): Read timed out. (read timeout=8)"
    )


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    recorded: List[Dict[str, Any]] = []
    monkeypatch.setattr(integrations, "_audit_key_action", lambda api_key, **fields: recorded.append(fields))
    return recorded


@pytest.fixture
def cleared(monkeypatch: pytest.MonkeyPatch) -> List[bool]:
    calls: List[bool] = []
    real = integrations.get_cache_manager

    class _Manager:
        def __getattr__(self, name: str) -> Any:
            return getattr(real(), name)

        def invalidate_after_external_write(self) -> None:
            calls.append(True)

    manager = _Manager()
    monkeypatch.setattr(integrations, "get_cache_manager", lambda: manager)
    return calls


def _errors(caplog: pytest.LogCaptureFixture) -> List[logging.LogRecord]:
    # The proxy's own lines only: these fakes run without a Vault, whose client logs its own.
    return [r for r in caplog.records if r.levelno >= logging.ERROR and r.name == integrations.logger.name]


@pytest.mark.parametrize("error", [_connection_refused(), _connection_aborted()], ids=["refused", "aborted"])
async def test_a_broken_connection_answers_503_and_still_rests_the_cluster(error: Exception) -> None:
    response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(error))
    assert response.status_code == 503
    assert health.is_tripped(CLUSTER_ID)


@pytest.mark.parametrize(
    "error", [_connection_refused(), _connection_aborted(), _read_timeout()], ids=["refused", "aborted", "slow"]
)
async def test_the_answer_names_the_cluster_and_not_its_address(error: Exception) -> None:
    response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(error))
    text = response.error or ""
    assert CLUSTER_ID in text
    for leaked in (ADDRESS, "8443", "HTTPSConnectionPool", "Caused by"):
        assert leaked not in text, f"{leaked!r} reached the integrator: {text}"


async def test_a_broken_connection_is_a_warning_without_a_traceback(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(_connection_aborted()))
    assert _errors(caplog) == []
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == integrations.logger.name]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert warnings[0].exc_info is None
    assert CLUSTER_ID in warnings[0].getMessage()


@pytest.mark.parametrize(
    "error,code", [(_connection_aborted(), "unreachable"), (_read_timeout(), "timeout")], ids=["aborted", "slow"]
)
async def test_a_failed_call_is_audited_once(audits: List[Dict[str, Any]], error: Exception, code: str) -> None:
    await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(error))
    assert [(a["result"], a["error_message"]) for a in audits] == [("failure", code)]


@pytest.mark.usefixtures("fence_calls")
@pytest.mark.parametrize(
    "error,status", [(_connection_aborted(), 503), (_read_timeout(), 504)], ids=["aborted", "slow"]
)
async def test_a_write_without_an_answer_may_have_landed_and_clears_the_lists(
    cleared: List[bool], error: Exception, status: int
) -> None:
    response, _ = await call_raw_proxy(WILDCARD, "POST", NETWORKS, session=RaisingSession(error))
    assert response.status_code == status
    assert "may" in (response.error or ""), response.error
    assert cleared, "a write that may have landed leaves no stale list behind"


@pytest.mark.parametrize(
    "error", [_connection_aborted(), _read_timeout()], ids=["aborted", "slow"]
)
async def test_a_read_without_an_answer_clears_nothing(cleared: List[bool], error: Exception) -> None:
    response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(error))
    assert "may" not in (response.error or "")
    assert cleared == []


async def test_a_fault_in_this_service_is_still_a_500_at_error_with_its_traceback(
    caplog: pytest.LogCaptureFixture, audits: List[Dict[str, Any]]
) -> None:
    with caplog.at_level(logging.INFO):
        response, _ = await call_raw_proxy(
            WILDCARD, "GET", NETWORKS, session=RaisingSession(ValueError("bug in the handler"))
        )
    assert response.status_code == 500
    errors = _errors(caplog)
    assert errors and errors[0].exc_info, "a fault keeps its traceback"
    assert not health.is_tripped(CLUSTER_ID), "a fault in this service says nothing about the cluster"
    assert [a["result"] for a in audits] == ["failure"]


# ---- the breaker's reason ----------------------------------------------------------------------


async def test_the_next_call_shed_by_the_breaker_carries_no_address_either() -> None:
    """The trip's reason reaches every later caller of the cluster through the shared 503."""
    await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(_connection_aborted()))
    assert health.is_tripped(CLUSTER_ID)
    for leaked in (ADDRESS, "8443", "HTTPSConnectionPool"):
        assert leaked not in (health.get_reason(CLUSTER_ID) or "")
    refusal, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(_connection_aborted()))
    assert refusal.status_code == 503
    for leaked in (ADDRESS, "8443", "HTTPSConnectionPool"):
        assert leaked not in str(refusal.detail), refusal.detail


def test_any_recorder_s_raw_text_is_stored_without_the_address() -> None:
    health.record_failure(CLUSTER_ID, f"HTTPSConnectionPool(host='{ADDRESS}', port=8443): Max retries exceeded")
    reason = health.get_reason(CLUSTER_ID) or ""
    assert ADDRESS not in reason and "8443" not in reason
    assert "Max retries exceeded" in reason, "the cause is kept"


# ---- an answer cut off mid-body ----------------------------------------------------------------


def _cut_off() -> Exception:
    return requests.exceptions.ChunkedEncodingError(
        f"('Connection broken: IncompleteRead(0 bytes read)', IncompleteRead(0 bytes read)) "
        f"HTTPSConnectionPool(host='{ADDRESS}', port=8443)"
    )


@pytest.mark.usefixtures("fence_calls")
async def test_a_write_whose_answer_was_cut_off_is_a_502_that_may_have_landed(
    cleared: List[bool], audits: List[Dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        response, _ = await call_raw_proxy(WILDCARD, "POST", NETWORKS, session=RaisingSession(_cut_off()))
    assert response.status_code == 502
    assert response.error == f"The answer from {CLUSTER_ID} was cut off; the change may still have been applied"
    assert cleared
    assert not health.is_tripped(CLUSTER_ID), "the daemon answered: the cluster is up"
    assert [a["error_message"] for a in audits] == ["cut_off"]
    assert _errors(caplog) == []


async def test_a_read_whose_answer_was_cut_off_is_a_502_without_a_write_note(cleared: List[bool]) -> None:
    response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(_cut_off()))
    assert response.status_code == 502
    assert response.error == f"The answer from {CLUSTER_ID} was cut off"
    assert cleared == []


# ---- one record per call -----------------------------------------------------------------------


class ArrayAnswer:
    """A peer that answers a JSON array, which the response model refuses after the audit."""

    def _answer(self, url: str, **kwargs: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 200
        response._content = b"[1, 2]"
        return response

    get = post = put = patch = delete = _answer


@pytest.mark.usefixtures("fence_calls")
async def test_a_fault_after_the_answer_was_recorded_adds_no_second_record(
    cleared: List[bool], audits: List[Dict[str, Any]]
) -> None:
    response, _ = await call_raw_proxy(WILDCARD, "POST", NETWORKS, session=ArrayAnswer())
    assert response.status_code == 500
    assert [a["result"] for a in audits] == ["success"], audits
    assert "may still have been applied" in (response.error or ""), "the daemon accepted it"
    assert cleared


# ---- failures before the call is sent ----------------------------------------------------------


@pytest.mark.parametrize(
    "error,status,code",
    [
        (_connection_refused(), 503, "unreachable"),
        (RuntimeError(f"bug near HTTPSConnectionPool(host='{ADDRESS}', port=8443)"), 500, "internal"),
    ],
    ids=["unreachable", "fault"],
)
async def test_a_failure_before_sending_names_the_cluster_and_is_audited(
    monkeypatch: pytest.MonkeyPatch, audits: List[Dict[str, Any]], cleared: List[bool],
    error: Exception, status: int, code: str,
) -> None:
    def fail(_plan: Any) -> None:
        raise error

    monkeypatch.setattr(integrations, "assert_plan_segments", fail)
    response, session = await call_raw_proxy(WILDCARD, "GET", NETWORKS)
    assert response.status_code == status
    assert CLUSTER_ID in (response.error or "")
    for leaked in (ADDRESS, "8443", "HTTPSConnectionPool", "bug"):
        assert leaked not in (response.error or ""), response.error
    assert [(a["result"], a["error_message"]) for a in audits] == [("failure", code)]
    assert session.calls == [], "nothing was sent"
    assert cleared == []


async def test_a_pinned_certificate_mismatch_before_sending_is_logged_as_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, audits: List[Dict[str, Any]]
) -> None:
    from app.services.lxd.exceptions import LXDTransportPinError

    def fail(_plan: Any) -> None:
        raise LXDTransportPinError("the cluster presented another certificate")

    monkeypatch.setattr(integrations, "assert_plan_segments", fail)
    with caplog.at_level(logging.INFO):
        response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS)
    assert response.status_code == 503
    assert _errors(caplog), "a certificate that changed under a pin is a security event"
    assert [a["error_message"] for a in audits] == ["unreachable"]


@pytest.mark.usefixtures("fence_calls")
async def test_an_isolation_read_that_fails_sends_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch, audits: List[Dict[str, Any]]
) -> None:
    monkeypatch.setattr(integrations, "is_party_bounded", lambda api_key, cluster_id: True)
    monkeypatch.setattr(integrations, "_raw_isolation_targets", lambda request, project: ["default"])

    def unreadable(_client: Any, _name: str) -> Any:
        raise _connection_refused()

    monkeypatch.setattr(integrations, "_project_isolation_config", unreadable)
    response, session = await call_raw_proxy(WILDCARD, "POST", NETWORKS)
    assert response.status_code == 502
    assert "nothing was sent" in (response.error or "")
    assert session.calls == []
    refused = [a for a in audits if (a.get("details") or {}).get("refused") == "project_isolation_unknown"]
    assert len(refused) == 1
    assert ADDRESS not in str(refused[0])


# ---- nothing sent, nothing in doubt ------------------------------------------------------------


@pytest.mark.usefixtures("fence_calls")
async def test_a_write_that_failed_before_it_was_sent_does_not_say_it_may_have_landed(
    monkeypatch: pytest.MonkeyPatch, cleared: List[bool], audits: List[Dict[str, Any]]
) -> None:
    def unreachable(*_args: Any, **_kwargs: Any) -> Any:
        raise _connection_refused()

    # The last step before the call is sent; the fake cluster answers whatever comes after it.
    monkeypatch.setattr(integrations, "raw_stranding_target", unreachable)
    response, session = await call_raw_proxy(WILDCARD, "POST", NETWORKS)
    assert session.calls == [], "the failure came before the call"
    assert response.status_code == 503
    assert response.error == f"Could not reach {CLUSTER_ID}"
    assert cleared == [], "no list changed"


@pytest.mark.usefixtures("fence_calls")
async def test_a_certificate_failure_on_the_send_is_logged_as_an_error(
    caplog: pytest.LogCaptureFixture, audits: List[Dict[str, Any]]
) -> None:
    mismatch = requests.exceptions.SSLError(
        f"HTTPSConnectionPool(host='{ADDRESS}', port=8443): the cluster presented another certificate"
    )
    with caplog.at_level(logging.INFO):
        response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS, session=RaisingSession(mismatch))
    assert response.status_code == 503
    assert _errors(caplog), "a certificate that changed under a pin is a security event"
    assert ADDRESS not in (response.error or "")
    assert [a["error_message"] for a in audits] == ["unreachable"]


async def test_a_saturated_proxy_answers_a_fixed_text(monkeypatch: pytest.MonkeyPatch) -> None:
    real = integrations.run_blocking

    async def saturated(fn: Any, *args: Any, **kwargs: Any) -> Any:
        if fn is integrations.raw_request:
            raise BlockingPoolFull("raw_proxy[GET cluster-a]", 64)
        return await real(fn, *args, **kwargs)

    monkeypatch.setattr(integrations, "run_blocking", saturated)
    response, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS)
    assert response.status_code == 503
    assert response.error == "Proxy saturated, retry shortly"


@pytest.mark.usefixtures("fence_calls")
async def test_an_isolation_read_the_cluster_refuses_sends_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch, audits: List[Dict[str, Any]]
) -> None:
    from pylxd.exceptions import LXDAPIException

    monkeypatch.setattr(integrations, "is_party_bounded", lambda api_key, cluster_id: True)
    monkeypatch.setattr(integrations, "_raw_isolation_targets", lambda request, project: ["default"])
    refusal = requests.Response()
    refusal.status_code = 500
    refusal._content = b'{"error": "database is locked", "error_code": 500}'

    def refused(_client: Any, _name: str) -> Any:
        raise LXDAPIException(refusal)

    monkeypatch.setattr(integrations, "_project_isolation_config", refused)
    response, session = await call_raw_proxy(WILDCARD, "POST", NETWORKS)
    assert response.status_code == 502
    assert session.calls == []
    assert [a["details"]["refused"] for a in audits] == ["project_isolation_unknown"]
