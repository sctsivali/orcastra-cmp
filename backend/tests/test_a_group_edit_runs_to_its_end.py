"""Editing an LXD group replaces its permissions one at a time, in one worker call.

The group is emptied first, so an edit that stops half way strips people of their access. A caller
that leaves must not stop it, a permission LXD refuses is named, and everything the edit was not
asked to change is written back.
"""

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from pylxd.exceptions import LXDAPIException

from app.routers import permissions
from app.services import write_audit
from app.services.lxd import group_permissions


def _permission(kind: str, name: str) -> Dict[str, str]:
    return {"entity_type": kind, "url": f"/1.0/{kind}s/{name}", "entitlement": "can_view"}


class _Refused:
    status_code = 400

    def json(self) -> Any:
        return {"error": "the project cannot be viewed by the group"}


class _Group:
    """LXD's group: PUT replaces the description and the permissions."""

    def __init__(self) -> None:
        self.state: Dict[str, Any] = {"description": "kept", "permissions": [_permission("project", "old")]}
        self.refuses: List[str] = []
        self.on_clear = lambda: None

    def _answer(self) -> Any:
        body = {"metadata": {**self.state, "permissions": list(self.state["permissions"])}}
        return SimpleNamespace(status_code=200, json=lambda: body)

    def get(self, timeout: Any = None) -> Any:
        return self._answer()

    def patch(self, json: Dict[str, Any], timeout: Any = None) -> Any:
        self.state.update(json)
        self.on_clear()
        return self._answer()

    def put(self, json: Dict[str, Any], timeout: Any = None) -> Any:
        if any(p["url"] in self.refuses for p in json["permissions"]):
            raise LXDAPIException(_Refused())
        self.state = {"description": json.get("description", ""), "permissions": list(json["permissions"])}
        return self._answer()


@pytest.fixture
def group(monkeypatch: pytest.MonkeyPatch) -> _Group:
    held = _Group()
    client = SimpleNamespace(api=SimpleNamespace(auth=SimpleNamespace(groups={"ops": held})))
    held.cleared, held.rows = [], []

    async def allowed(*_args: Any) -> None:
        return None

    monkeypatch.setattr(group_permissions.time, "sleep", lambda _s: None)
    monkeypatch.setattr(permissions, "verify_cluster_access", lambda _host: None)
    monkeypatch.setattr(permissions, "verify_whole_cluster_access", allowed)
    monkeypatch.setattr(permissions, "connect_or_get_client", lambda _service, _host: client)
    monkeypatch.setattr(permissions, "_known_incus", lambda _client: False)
    monkeypatch.setattr(permissions, "_forget_permission_lists", lambda: held.cleared.append(True))
    monkeypatch.setattr(
        write_audit.get_activity_logger(), "log_activity", lambda **row: held.rows.append(row)
    )
    return held


def _update(**fields: Any) -> Any:
    return permissions.update_group(
        "ops", permissions.GroupUpdateRequest(**fields), host="qa",
        lxd_service=None, _=None, db=object(), user=None,
    )


async def test_projects_go_first_and_the_description_is_kept(group: _Group) -> None:
    wanted = [_permission("instance", "vm"), _permission("project", "p")]
    answer = await _update(permissions=wanted)
    assert group.state == {"description": "kept", "permissions": [wanted[1], wanted[0]]}
    assert answer["not_saved"] == []
    assert group.cleared


async def test_an_entity_type_outside_the_known_ones_is_still_saved(group: _Group) -> None:
    wanted = [_permission("identity_provider_group", "x")]
    await _update(permissions=wanted)
    assert group.state["permissions"] == wanted


async def test_a_refused_permission_is_named_and_the_rest_are_saved(group: _Group) -> None:
    bad, good = _permission("instance", "hidden"), _permission("instance", "vm")
    group.refuses = [bad["url"]]
    answer = await _update(permissions=[bad, good])
    assert group.state["permissions"] == [good]
    assert answer["not_saved"] == [bad] and "1 of 2" in answer["message"]
    assert [(r["action"], r["result"]) for r in group.rows] == [("lxd.group.update", "success")]
    assert group.rows[0]["details"]["not_saved"] == 1


async def test_a_description_edit_keeps_the_permissions(group: _Group) -> None:
    before = list(group.state["permissions"])
    await _update(description="")
    assert group.state == {"description": "", "permissions": before}


async def test_a_caller_that_leaves_does_not_strip_the_group(group: _Group) -> None:
    emptied, go = threading.Event(), threading.Event()
    group.on_clear = lambda: (emptied.set(), go.wait(10))
    wanted = [_permission("project", "p"), _permission("instance", "vm")]
    edit = asyncio.create_task(_update(permissions=wanted))
    assert await asyncio.to_thread(emptied.wait, 10)
    assert group.state["permissions"] == [], "the edit is at its most fragile point"

    edit.cancel()
    await asyncio.sleep(0)
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await edit
    assert group.state["permissions"] == wanted
    assert group.cleared, "the cached lists must not keep the old group"
    assert len(group.rows) == 1


async def test_two_edits_of_one_cluster_never_interleave(group: _Group) -> None:
    first_empty, go = threading.Event(), threading.Event()
    group.on_clear = lambda: (first_empty.set(), go.wait(10)) if not first_empty.is_set() else None
    one, two = [_permission("project", "one")], [_permission("project", "two")]
    first = asyncio.create_task(_update(permissions=one))
    assert await asyncio.to_thread(first_empty.wait, 10)
    second = asyncio.create_task(_update(permissions=two))
    await asyncio.sleep(0.05)
    assert group.state["permissions"] == [], "the second edit waits for the first"
    go.set()
    await asyncio.gather(first, second)
    assert group.state["permissions"] == two


async def test_access_lost_while_queued_stops_the_write(group: _Group, monkeypatch) -> None:
    from fastapi import HTTPException

    asked = []

    async def lost_on_second(*_args: Any) -> None:
        asked.append(True)
        if len(asked) > 1:
            raise HTTPException(status_code=403, detail="shared")

    monkeypatch.setattr(permissions, "verify_whole_cluster_access", lost_on_second)
    with pytest.raises(HTTPException) as caught:
        await _update(permissions=[])
    assert caught.value.status_code == 403
    assert group.state["permissions"], "nothing was cleared"
    assert group.rows[0]["error_code"] == "FORBIDDEN"


@pytest.mark.parametrize("stage,partly", [("clear", False), ("after", True)])
async def test_an_edit_that_breaks_off_says_whether_the_group_changed(group: _Group, monkeypatch, stage, partly) -> None:
    from fastapi import HTTPException

    class _Locked:
        status_code = 500

        def json(self) -> Any:
            return {"error": "database is locked"}

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise LXDAPIException(_Locked())

    monkeypatch.setattr(group, "patch" if stage == "clear" else "get", broken)
    with pytest.raises(HTTPException) as caught:
        await _update(permissions=[_permission("project", "p")])
    assert caught.value.status_code == 502
    assert ("may have lost permissions" in caught.value.detail) is partly
    assert group.rows[0]["result"] == "failure"
    assert bool((group.rows[0]["details"] or {}).get("partly_applied")) is partly


def test_a_permission_list_has_a_ceiling() -> None:
    from pydantic import ValidationError

    many = [_permission("project", "p")] * (permissions.MAX_GROUP_PERMISSIONS + 1)
    with pytest.raises(ValidationError):
        permissions.GroupUpdateRequest(permissions=many)
