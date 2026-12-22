"""What a Tenant reads outside the instance record: console answers, events, sessions, tags, ACLs."""

import asyncio
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.core.error_sanitizer import cluster_error_text  # noqa: E402
from app.core.host_detail import acl_for_tier  # noqa: E402
from app.core.person_names import session_for_tier  # noqa: E402
from app.models.schemas import TagCategoryResponse, TagListResponse, TagResponse  # noqa: E402
from app.routers import events  # noqa: E402
from app.routers.network_acls import NetworkACLInfo  # noqa: E402
from app.services import console_service  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app"
ME, STAFF = "ops@example.test", "staff@provider.test"
RAW = "HTTPSConnectionPool(host='192.0.2.10', port=8443): Max retries exceeded with url: /1.0 (Caused by ConnectTimeoutError())"


def test_a_transport_error_reads_as_a_sentence_and_the_daemons_words_stay() -> None:
    assert cluster_error_text(RAW) == "the cluster could not be reached in time"
    assert cluster_error_text(RuntimeError("Image not found")) == "Image not found"
    assert cluster_error_text(None) == ""


@pytest.mark.parametrize("read", ["get_startup_order", "get_instance_iso", "get_instance_capabilities"])
def test_a_failed_console_read_never_answers_with_the_exception(read: str, monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise ConnectionError(RAW)

    service = console_service.ConsoleService.__new__(console_service.ConsoleService)
    lxd = SimpleNamespace(ensure_connection=lambda host: True, get_client_with_reconnect=fail)
    monkeypatch.setattr(console_service.ConsoleService, "lxd_service", lxd, raising=False)
    monkeypatch.setattr("app.services.lxd_ws.read_instance", fail)
    arguments = {"host": "c1"} if read == "get_startup_order" else {"instance_name": "web-01", "host": "c1"}
    _value, error = getattr(service, read)(**arguments)
    assert error and "192.0.2.10" not in error and "Pool" not in error
    assert error.endswith("Retry the request.")


def test_no_tenant_reachable_console_answer_is_built_from_an_exception() -> None:
    source = (APP / "services" / "console_service.py").read_text() + (APP / "routers" / "console.py").read_text()
    assert not re.search(r"(?:return .*|error=|detail=)\bstr\(e(?:xc)?\)|\{str\(e\)\}\"[),]", "\n".join(line for line in source.splitlines() if "logger." not in line))


def test_both_503_handlers_clean_what_they_answer() -> None:
    source = (APP / "main.py").read_text()
    assert '"detail": str(exc)' not in source


FRAME = {
    "type": "operation", "instance": "web-01", "err": 'pool "tank" on node-2 is full', "location": "node-2",
    "requestor": {"username": STAFF, "address": "192.0.2.44:5000"}, "status": "Failure",
}


def test_a_tenant_frame_loses_the_host_side_and_the_shared_frame_is_untouched() -> None:
    out = events.frame_for_tier(FRAME, "tenant")
    assert out["err"] == events.TENANT_OPERATION_ERROR and out["status"] == "Failure"
    assert out["requestor"] is None and out["location"] is None
    assert FRAME["requestor"]["username"] == STAFF
    assert events.frame_for_tier(FRAME, "partner") is FRAME
    assert events.frame_for_tier({**FRAME, "err": ""}, "tenant")["err"] == ""
    assert "requestor" not in events.frame_for_tier({"type": "x"}, "tenant")


def _live(email, role, integration=None):
    return {"user": {"id": "u-1", "email": email, "role": role}, "is_break_glass": True, "integration": integration}


def _audit(email, role, integration=None):
    return {"user_id": "u-1", "user_email": email, "user_role": role, "is_break_glass": True, "integration": integration}


@pytest.mark.parametrize("shape", [_live, _audit])
def test_a_session_keeps_the_access_visible_and_hides_the_person(shape) -> None:
    out = session_for_tier(shape(STAFF, "admin"), tier="tenant", caller_email=ME)
    assert STAFF not in str(out) and "u-1" not in str(out)
    assert out["user_label"] == "Your provider" and out["is_break_glass"] is True and "admin" in str(out)
    assert session_for_tier(shape("x@y.test", "tenant"), tier="tenant", caller_email=ME)["user_label"] == "Another user"
    own = session_for_tier(shape(ME, "tenant"), tier="tenant", caller_email=ME)
    assert ME in str(own) and own["user_label"] is None
    assert STAFF in str(session_for_tier(shape(STAFF, "admin"), tier="partner", caller_email=ME))


@pytest.mark.parametrize("shape", [_live, _audit])
def test_a_console_link_session_names_the_customer_only_to_that_customer(shape) -> None:
    key = {"api_key_id": "oak_1", "app_name": "Hub", "subject_external_id": "7", "subject_email": "x@y.test"}
    other = session_for_tier(shape("", "unknown", dict(key)), tier="tenant", caller_email=ME)
    assert other["integration"] is None and other["user_label"] == "Your provider"
    mine = session_for_tier(shape("", "unknown", {**key, "subject_email": ME}), tier="tenant", caller_email=ME)
    assert mine["integration"]["subject_email"] == ME and "oak_1" not in str(mine)


def test_a_tenant_reads_acl_rules_without_the_providers_notes() -> None:
    acl = NetworkACLInfo(name="web", description="for ACME", ingress=[{"action": "allow", "description": "ACME uplink"}], config={"user.note": "x"})
    out = acl_for_tier(acl, "tenant")
    assert out.ingress == [{"action": "allow"}] and out.description == "" and out.config == {}
    assert "ACME" not in out.model_dump_json() and acl.ingress[0]["description"] == "ACME uplink"
    assert acl.description == "for ACME" and acl_for_tier(acl, "partner") is acl
    source = (APP / "routers" / "network_acls.py").read_text()
    assert source.count("acl_for_tier(") == 2, "the list and the detail both cut the ACL"


def _tag(ident, name, system=False):
    now = "2026-01-01T00:00:00+00:00"
    return TagResponse(id=ident, name=name, category_id=1, is_system=system, usage_count=99, created_by=STAFF,
                       created_at=now, updated_at=now)


def test_a_tenant_reads_the_tags_on_its_own_instances(monkeypatch) -> None:
    from app.services import tag_service

    now = "2026-01-01T00:00:00+00:00"
    category = TagCategoryResponse(id=1, prefix="app_", name="App", is_active=True, is_system=True, tag_count=40,
                                   created_at=now, updated_at=now)
    full = TagListResponse(tags=[_tag(1, "app_mine"), _tag(2, "app_rival"), _tag(3, "env_prod", True)], total=3,
                           categories=[category])
    rows = [("app_mine", "c1", None, "web-01"), ("app_mine", "c1", "x", "theirs"), ("app_rival", "c1", "x", "theirs"),
            ("app_rival", None, None, "web-01")]

    class Db:
        async def execute(self, _query):
            return SimpleNamespace(all=lambda: rows)

    monkeypatch.setattr(tag_service, "can_view_instance", lambda host, project, name: (project, name) == ("default", "web-01"))
    service = tag_service.TagService.__new__(tag_service.TagService)
    service.db = Db()
    out = asyncio.run(service.tenant_tag_list(full))
    assert {tag.name: tag.usage_count for tag in out.tags} == {"app_mine": 1, "env_prod": 0}
    assert all(tag.created_by is None for tag in out.tags)
    assert out.total == 2 and out.categories[0].tag_count == 2
    assert full.tags[0].created_by == STAFF
