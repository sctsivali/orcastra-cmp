"""Saving a resource's tags either lands whole or changes nothing.

The old tags were deleted and committed before the new ones were written, and a tag named twice broke
the second write: the request answered 500 and the resource had no tags left.
"""

from __future__ import annotations

from typing import Any, List
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.models.db_models import Tag, TagAssignment, TagCategory
from app.models.schemas import BulkTagAssignRequest
from app.services.tag_service import TagService
from tests._sqlite_session import sqlite_session

VM = {"resource_type": "instance", "resource_id": "web", "resource_host": "nuc1", "resource_project": "shop"}


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> TagService:
    db = sqlite_session(TagCategory, Tag, TagAssignment)
    made = TagService(db)
    made.cache = MagicMock()
    return made


async def _tags(service: TagService, **where: Any) -> List[str]:
    where = where or VM
    rows = (await service.db.execute(
        select(Tag.name).join(TagAssignment, TagAssignment.tag_id == Tag.id)
        .where(*[getattr(TagAssignment, key) == value for key, value in where.items()]).order_by(Tag.name)
    )).scalars().all()
    return list(rows)


async def _counts(service: TagService) -> dict:
    return {name: count for name, count in (await service.db.execute(select(Tag.name, Tag.usage_count))).all()}


async def test_a_tag_named_twice_is_saved_once(service) -> None:
    await service.set_resource_tags(tags=["loc_jakarta"], **VM)
    answer = await service.set_resource_tags(tags=["prod", "Prod ", "prod", " ", "env_test"], **VM)
    assert answer.success and answer.assigned_tags == ["prod", "env_test"]
    assert await _tags(service) == ["env_test", "prod"]
    assert await _counts(service) == {"loc_jakarta": 0, "prod": 1, "env_test": 1}


async def test_adding_the_same_tag_twice_is_one_assignment(service) -> None:
    request = BulkTagAssignRequest(tags=["prod", "PROD"], **VM)
    assert (await service.assign_tags_to_resource(request)).assigned_tags == ["prod"]
    assert (await service.assign_tags_to_resource(request)).assigned_tags == ["prod"]
    assert await _tags(service) == ["prod"] and await _counts(service) == {"prod": 1}


async def test_saving_the_same_tags_again_does_not_inflate_the_count(service) -> None:
    for _ in range(3):
        await service.set_resource_tags(tags=["prod", "blue"], **VM)
    assert await _counts(service) == {"prod": 1, "blue": 1}


async def test_a_write_that_fails_leaves_the_old_tags(service) -> None:
    await service.set_resource_tags(tags=["prod", "blue"], **VM)
    sync = service.db.sync

    def _refuse(session: Any, _context: Any, _instances: Any) -> None:
        if any(isinstance(row, TagAssignment) for row in session.new):
            raise IntegrityError("insert", {}, Exception("somebody else saved it"))

    event.listen(sync, "before_flush", _refuse)
    try:
        with pytest.raises(IntegrityError):
            await service.set_resource_tags(tags=["green"], **VM)
    finally:
        event.remove(sync, "before_flush", _refuse)
    await service.db.rollback()
    assert await _tags(service) == ["blue", "prod"]


async def test_a_tag_that_cannot_exist_is_named_and_the_rest_is_saved(service) -> None:
    answer = await service.set_resource_tags(tags=["prod", "no spaces allowed!", "blue"], **VM)
    assert not answer.success and answer.failed_tags == ["no spaces allowed!"]
    assert await _tags(service) == ["blue", "prod"]


async def test_a_tag_that_could_not_be_looked_up_costs_none_of_them(service, monkeypatch) -> None:
    """Saving the rest would drop a tag the resource has and the user asked to keep."""
    await service.set_resource_tags(tags=["alpha", "beta"], **VM)
    found = service.get_or_create_tag

    async def flaky(name: str, *args: Any, **kwargs: Any) -> Tag:
        if name == "beta":
            raise OperationalError("SELECT", {}, Exception("connection reset"))
        return await found(name, *args, **kwargs)

    monkeypatch.setattr(service, "get_or_create_tag", flaky)
    answer = await service.set_resource_tags(tags=["alpha", "beta", "gamma"], **VM)
    assert not answer.success and answer.failed_tags == ["beta"] and answer.assigned_tags == []
    assert "No tag was changed" in answer.message
    assert await _tags(service) == ["alpha", "beta"]


async def test_a_save_of_only_unusable_names_changes_nothing(service) -> None:
    await service.set_resource_tags(tags=["prod"], **VM)
    answer = await service.set_resource_tags(tags=["no spaces!"], **VM)
    assert not answer.success and answer.failed_tags == ["no spaces!"] and answer.assigned_tags == []
    assert await _tags(service) == ["prod"]


async def test_clearing_every_tag(service) -> None:
    await service.set_resource_tags(tags=["prod"], **VM)
    await service.set_resource_tags(tags=[], **VM)
    assert await _tags(service) == [] and await _counts(service) == {"prod": 0}


@pytest.mark.parametrize("kind", [
    {"resource_type": "node", "resource_id": "nuc1", "resource_host": None, "resource_project": None},
    {"resource_type": "project", "resource_id": "shop", "resource_host": "nuc1", "resource_project": None},
])
async def test_a_double_row_from_before_is_removed_and_healed(service, kind) -> None:
    """A node or a project has no value in every column of the constraint, so doubles were stored."""
    tag = await service.get_or_create_tag("prod")
    service.db.add_all([TagAssignment(tag_id=tag.id, **kind), TagAssignment(tag_id=tag.id, **kind)])
    await service.db.commit()
    assert await service.remove_tag_from_resource("prod", **kind) is True
    assert await service.remove_tag_from_resource("prod", **kind) is False
    assert await _counts(service) == {"prod": 0}

    service.db.add_all([TagAssignment(tag_id=tag.id, **kind), TagAssignment(tag_id=tag.id, **kind)])
    await service.db.commit()
    await service.set_resource_tags(tags=["prod"], **kind)
    assert await _counts(service) == {"prod": 1}


async def test_two_people_making_the_same_tag_share_it(service, monkeypatch) -> None:
    """The second insert of a name loses the race and uses the row the first one made."""
    seen = {"first": True}
    real = service.db.execute

    async def _late(statement: Any, *args: Any, **kwargs: Any) -> Any:
        result = await real(statement, *args, **kwargs)
        if seen.pop("first", None):
            service.db.sync.connection().exec_driver_sql(
                "insert into tags (name, display_name, usage_count, created_at, updated_at) "
                "values ('prod', 'Prod', 0, '2026-01-01', '2026-01-01')")
            service.db.sync.commit()
        return result

    monkeypatch.setattr(service.db, "execute", _late)
    assert (await service.get_or_create_tag("prod")).name == "prod"
    monkeypatch.undo()
    assert len((await service.db.execute(select(Tag.id))).all()) == 1


@pytest.mark.parametrize("reachable", [True, False])
async def test_every_change_is_copied_to_the_cluster_and_its_failure_costs_nothing(service, monkeypatch, reachable) -> None:
    copied: List[List[str]] = []

    async def _copy(*_where: Any) -> bool:
        copied.append(await _tags(service))
        if not reachable:
            raise OSError("no route")
        return True

    service.lxd_service = object()
    monkeypatch.setattr(service, "_sync_tags_to_lxd", _copy)
    first = await service.set_resource_tags(tags=["prod", "blue"], **VM)
    assert await service.remove_tag_from_resource("blue", **VM)
    last = await service.set_resource_tags(tags=[], **VM)
    assert copied == [["blue", "prod"], ["prod"], []], "each time with what the resource holds then"
    assert (first.success, first.synced_to_lxd, last.synced_to_lxd) == (True, reachable, reachable)

    quiet = await service.set_resource_tags(tags=["prod"], sync_to_lxd=False, **VM)
    assert len(copied) == 3 and quiet.synced_to_lxd is False
