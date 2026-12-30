"""Small answers that blamed the wrong side: a repeated rule, an empty list sent as null, an outage as a 400."""

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.blocking import BlockingTimeout
from app.models.schemas import TagCategoryUpdate
from app.routers import cluster_members, instance_specifications, tenant_access
from app.routers.tenant_access import PolicyRuleCreate
from app.services.archive_service import ArchiveService, ArchiveServiceError
from app.services.lxd.exceptions import LXDConnectionError


def _rule(**changed) -> PolicyRuleCreate:
    return PolicyRuleCreate(**{"cluster_id": "nuc1", "project_name": "shop", "instance_name": "*", **changed})


def test_two_rules_for_one_scope_are_refused_by_name() -> None:
    with pytest.raises(HTTPException) as refused:
        tenant_access._refuse_repeated_rules([_rule(), _rule(permissions=["operate"])])
    assert refused.value.status_code == 422
    assert "'shop'" in refused.value.detail and "'nuc1'" in refused.value.detail


@pytest.mark.parametrize("changed", [{"cluster_id": "nuc2"}, {"project_name": "blog"}, {"instance_name": "web"}])
def test_rules_that_differ_in_one_part_are_two_rules(changed) -> None:
    tenant_access._refuse_repeated_rules([_rule(), _rule(**changed)])


def test_a_category_keeps_its_name() -> None:
    assert "name" not in TagCategoryUpdate(color="#ffffff").model_dump(exclude_unset=True)
    with pytest.raises(ValidationError):
        TagCategoryUpdate(name=None)


def test_a_member_without_groups_is_read() -> None:
    assert cluster_members._member_of({"server_name": "a", "groups": None, "roles": None}, "a").groups == []


@pytest.mark.parametrize("outage", [BlockingTimeout("x", 1), LXDConnectionError("Could not connect to nuc1")])
def test_an_outage_is_not_told_as_a_refused_specification(outage) -> None:
    with pytest.raises(type(outage)):
        instance_specifications._raise_service_error(outage, "nuc1")


def test_a_refused_specification_is_still_a_400() -> None:
    with pytest.raises(HTTPException) as refused:
        instance_specifications._raise_service_error(RuntimeError("Invalid config"), "nuc1")
    assert refused.value.status_code == 400


async def test_a_login_page_in_front_of_the_archive_is_an_archive_failure(monkeypatch) -> None:
    service = ArchiveService.__new__(ArchiveService)
    client = httpx.AsyncClient(
        base_url="https://archive.example.test",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="<html>Sign in</html>")),
    )

    async def _client():
        return client

    monkeypatch.setattr(service, "_get_client", _client)
    with pytest.raises(ArchiveServiceError, match="did not answer with JSON"):
        await service._get("/_cat/indices")
    await client.aclose()
