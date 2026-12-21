"""A task journal sweep or seed that meets a down or slow cluster logs one WARNING line.

The follower revisits every connected cluster on a timer. A cluster that does not answer is an
operating condition the cluster's own status already shows, so a traceback per sweep only buries
real faults. A cluster that refuses the read is a refusal, also WARNING. Anything else is a fault
in this service: ERROR with its traceback, so it is seen and can be diagnosed.
"""

import logging
import os
from typing import Any, List

import pytest
import requests
from pylxd import exceptions as pylxd_exceptions
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.services.lxd import health  # noqa: E402
from app.services.task_journal import follower as follower_module  # noqa: E402
from app.services.task_journal.follower import JournalFollower  # noqa: E402
from tests._follower_fakes import FakeHub, NoIdentities  # noqa: E402
from tests._journal_fakes import FakeSessionMaker  # noqa: E402

HOST = "qa-down"


def _unreachable() -> Exception:
    return requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='down.example.test', port=443): Max retries exceeded with url: "
        "/1.0/operations?recursion=1&all-projects=true (Caused by ReadTimeoutError(\"Read timed out.\"))"
    )


def _refused() -> Exception:
    return pylxd_exceptions.LXDAPIException(
        SimpleNamespace(status_code=403, json=lambda: {"error": "not authorized"}, text="not authorized")
    )


@pytest.fixture
def follower(monkeypatch: pytest.MonkeyPatch) -> JournalFollower:
    built = JournalFollower(
        FakeSessionMaker(), lambda: None, retry_seconds=15, database_url="x",
        hub=FakeHub(), engine_factory=lambda url: None, identities=NoIdentities(), excluded=frozenset(),
    )
    built._cluster_state[HOST] = "connected"
    recorded: List[Any] = []

    async def record(host: str, source: str, complete: bool, **_kwargs: Any) -> None:
        recorded.append((host, source, complete))

    monkeypatch.setattr(built, "_record_source_result", record)
    built.recorded = recorded  # type: ignore[attr-defined]
    health.clear(HOST)
    yield built
    health.clear(HOST)


def _lines(caplog: pytest.LogCaptureFixture, level: int) -> List[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == level and r.name == follower_module.logger.name]


def _raising(exc: Exception):
    async def sweep(host: str) -> Any:
        raise exc
    return sweep


@pytest.mark.parametrize("exc", [_unreachable(), _refused()], ids=["unreachable", "refused"])
async def test_a_sweep_on_a_cluster_that_did_not_answer_is_one_warning_line(
    follower: JournalFollower, caplog: pytest.LogCaptureFixture, exc: Exception
) -> None:
    with caplog.at_level(logging.INFO):
        await follower._per_host("reconcile", _raising(exc))
    warnings = _lines(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert warnings[0].exc_info is None, "no traceback for a cluster that did not answer"
    assert HOST in warnings[0].getMessage() and "reconcile" in warnings[0].getMessage()
    assert _lines(caplog, logging.ERROR) == []
    assert follower.recorded == [(HOST, "operations", False)]  # type: ignore[attr-defined]


async def test_a_fault_in_a_sweep_is_an_error_with_its_traceback(
    follower: JournalFollower, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        await follower._per_host("warnings", _raising(RuntimeError("bug in the sweep")))
    errors = _lines(caplog, logging.ERROR)
    assert len(errors) == 1 and errors[0].exc_info
    assert follower.recorded == [(HOST, "warnings", False)]  # type: ignore[attr-defined]


async def test_a_seed_on_a_cluster_that_did_not_answer_is_one_warning_line(
    follower: JournalFollower, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def seed_cluster(*_args: Any, **_kwargs: Any) -> Any:
        raise _unreachable()

    monkeypatch.setattr(follower_module.seed, "seed_cluster", seed_cluster)
    with caplog.at_level(logging.INFO):
        await follower._seed(HOST)
    warnings = _lines(caplog, logging.WARNING)
    assert len(warnings) == 1 and warnings[0].exc_info is None
    assert HOST in warnings[0].getMessage()
    assert _lines(caplog, logging.ERROR) == []


async def test_a_fault_in_a_seed_is_an_error_with_its_traceback(
    follower: JournalFollower, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def seed_cluster(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("bug in the seed")

    monkeypatch.setattr(follower_module.seed, "seed_cluster", seed_cluster)
    with caplog.at_level(logging.INFO):
        await follower._seed(HOST)
    errors = _lines(caplog, logging.ERROR)
    assert len(errors) == 1 and errors[0].exc_info
