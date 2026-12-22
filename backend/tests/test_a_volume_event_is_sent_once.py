"""A volume that landed is announced exactly once, whether or not its caller waited for the answer."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, List

import pytest

from app.routers import storage_volumes as volumes
from app.services import write_audit


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    sent: List[str] = []

    @asynccontextmanager
    async def unlocked(*_args: Any, **_kwargs: Any):
        yield

    async def target(*_args: Any, **_kwargs: Any) -> Any:
        write_audit.current_write().project = "shop"
        return object(), "shop"

    async def owner(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("no database here")

    def announce(_addon: str, event: str, host: str, project: str, name: str) -> None:
        sent.append(f"{event} {host}/{project}/{name}")

    monkeypatch.setattr(volumes, "serialize_cluster_configuration", unlocked)
    monkeypatch.setattr(volumes, "_volume_write_target", target)
    monkeypatch.setattr(volumes, "_announce", announce)
    monkeypatch.setattr(volumes, "_invalidate_volume_lists", lambda: None)
    monkeypatch.setattr(volumes, "verify_cluster_access", lambda _host: None, raising=False)
    monkeypatch.setattr(write_audit, "resolve_instance_job_organization", owner)
    monkeypatch.setattr(write_audit.get_activity_logger(), "log_activity", lambda **_row: None)
    return sent


async def _delete() -> Any:
    return await volumes.delete_storage_volume(
        volume_name="data", volume_type="custom", host="c1", pool="p", project="shop",
        lxd_service=object(), _=None, _rbac=None, db=None,
    )


@pytest.mark.parametrize("landed", [True, False])
async def test_a_caller_that_left_costs_no_event_and_invents_none(events, monkeypatch, landed) -> None:
    async def write(*_args: Any, **_kwargs: Any) -> None:
        if landed:
            write_audit.current_write().succeeded()
        raise asyncio.CancelledError

    monkeypatch.setattr(volumes, "_run_volume_write", write)
    with pytest.raises(asyncio.CancelledError):
        await _delete()
    assert events == (["volume.deleted c1/shop/data"] if landed else [])


async def test_an_answered_delete_is_announced_once(events, monkeypatch) -> None:
    async def write(*_args: Any, **_kwargs: Any) -> None:
        write_audit.current_write().succeeded()

    monkeypatch.setattr(volumes, "_run_volume_write", write)
    assert (await _delete())["success"]
    assert events == ["volume.deleted c1/shop/data"]
