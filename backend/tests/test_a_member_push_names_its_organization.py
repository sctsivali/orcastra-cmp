"""A member change sent to OrcaHub names the organization it is for.

OrcaHub used to pick the organization from the signing key, so a key that belongs to another one would
have written there. The body carries the id, a key OrcaHub refuses for that organization is replaced by
the next owner key. When a removal is sent, and sent again, is services/member_removals.py.
"""

import json
from typing import Any, Dict, List, Optional, Union

import pytest

from app.core.safe_http import SafeHTTPError
from app.models.db_models import Organization, OrganizationOwnerKey
from app.services import orcahub_sync
from tests._sqlite_session import org_tables, sqlite_session

WHO = "person@example.test"
OK: Dict[str, Any] = {"success": True, "data": {"synced": 1, "created": 0, "removed": 0}}


class Hub:
    def __init__(self) -> None:
        self.sent: List[tuple] = []
        self.by_key: Dict[str, Union[int, dict, bytes, Exception]] = {}

    async def post(self, url: str, *, content: bytes, headers: Dict[str, str]) -> tuple:
        key = headers["X-API-Key-ID"]
        self.sent.append((key, url, json.loads(content)))
        answer = self.by_key.get(key, OK)
        if isinstance(answer, int):
            raise SafeHTTPError(f"the app answered {answer}", status_code=answer)
        if isinstance(answer, Exception):
            raise answer
        return 200, answer if isinstance(answer, bytes) else json.dumps(answer).encode()

    @property
    def keys(self) -> List[str]:
        return [key for key, _url, _body in self.sent]

    @property
    def organizations(self) -> List[Optional[str]]:
        return [body.get("organizationExternalId") for _key, _url, body in self.sent]


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    hub = Hub()

    def creds(_org_id: int, key_id: str) -> Optional[Dict[str, str]]:
        if key_id.startswith("oak_dead"):
            return None
        return {"app_url": "https://hub.example.test/", "api_key_id": key_id, "api_key_secret": "s"}

    monkeypatch.setattr(orcahub_sync, "_credentials_of", creds)
    monkeypatch.setattr(orcahub_sync, "post_to_app", hub.post)
    return hub


def _org(org_id: int, key: Optional[str], external_id: Optional[str] = "", source: str = "orcahub") -> Organization:
    return Organization(id=org_id, name=f"Org {org_id}", slug=f"org-{org_id}", source=source, created_by="system",
                        external_id=f"ext-{org_id}" if external_id == "" else external_id, api_key_id=key,
                        is_active=True)


async def _db(*rows: Any) -> Any:
    db = sqlite_session(*org_tables())
    for row in rows:
        db.add(row)
        await db.commit()
    return db


async def _add(db: Any, role: str = "tenant") -> orcahub_sync.MemberPush:
    return await orcahub_sync.push_members_to_orcahub(db, 1, [{"email": WHO, "role": role, "action": "upsert"}])


# ── what is sent ───────────────────────────────────────────────────────────────────────────────

async def test_an_addition_names_its_organization_and_keeps_the_rest_of_the_body(hub: Hub) -> None:
    push = await _add(await _db(_org(1, "oak_one")))
    assert push.delivered and push.note is None
    assert hub.sent == [("oak_one", "https://hub.example.test/api/external/members/sync", {
        "organizationExternalId": "ext-1",
        "members": [{"email": WHO, "name": None, "role": "tenant", "action": "upsert"}],
    })]


async def test_an_organization_without_an_id_is_never_sent(hub: Hub) -> None:
    """Without the id OrcaHub could only guess from the key, which is what this replaces."""
    push = await _add(await _db(_org(1, "oak_one", external_id=None)))
    assert not push.delivered and push.note and hub.sent == []


@pytest.mark.parametrize("org", [_org(1, "oak_one", source="local"), _org(1, None)], ids=["local", "unowned"])
async def test_an_organization_orcahub_does_not_manage_says_nothing(hub: Hub, org: Organization) -> None:
    push = await _add(await _db(org))
    assert not push.delivered and push.note is None and hub.sent == []


# ── which key signs ────────────────────────────────────────────────────────────────────────────

def _owner(key: str) -> OrganizationOwnerKey:
    return OrganizationOwnerKey(organization_id=1, api_key_id=key, added_via="enroll", added_by="x")


@pytest.mark.parametrize("status", [409, 401])
async def test_a_key_of_another_organization_is_replaced_by_the_next_owner_key(hub: Hub, status: int) -> None:
    hub.by_key["oak_one"] = status
    push = await _add(await _db(_org(1, "oak_one"), _owner("oak_two")))
    assert push.delivered and push.note is None
    assert hub.keys == ["oak_one", "oak_two"] and hub.organizations == ["ext-1", "ext-1"]


async def test_when_every_key_is_the_wrong_one_the_push_failed(hub: Hub) -> None:
    hub.by_key.update({"oak_one": 409, "oak_two": 409})
    push = await _add(await _db(_org(1, "oak_one"), _owner("oak_two")))
    assert not push.delivered and push.note
    assert hub.keys == ["oak_one", "oak_two"]


@pytest.mark.parametrize("answer", [400, 403, 404, 429, 500, SafeHTTPError("no answer"), RuntimeError("x")],
                         ids=["400", "403", "404", "429", "500", "unreachable", "unexpected"])
async def test_no_other_refusal_is_tried_with_another_key(hub: Hub, answer: Any) -> None:
    """A timeout may have been applied already, and no other answer is about the key."""
    hub.by_key["oak_one"] = answer
    push = await _add(await _db(_org(1, "oak_one"), _owner("oak_two")))
    assert not push.delivered and push.note
    assert hub.keys == ["oak_one"]


# ── what OrcaHub did not do ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data", [
    {"skippedRole": [WHO]}, {"skippedBanned": [WHO]}, {"skippedAdmins": [WHO]}, {"skippedForeignDomain": [WHO]},
    {"skippedUnverified": [WHO]}, {"errors": ["<b>Call +62 000</b>"]},
], ids=lambda data: next(iter(data)))
async def test_a_person_orcahub_left_out_is_said_in_our_own_words(hub: Hub, data: Dict[str, Any]) -> None:
    hub.by_key["oak_one"] = {"data": {"synced": 0, "removed": 0, **data}}
    push = await _add(await _db(_org(1, "oak_one")), role="partner")
    assert push.delivered and push.note
    assert "+62" not in push.note and WHO not in push.note


@pytest.mark.parametrize("head", [b"", b"not json", b"[]", b'{"data": []}', b'{"data": {"errors": "x"}}'])
async def test_an_answer_that_cannot_be_read_is_not_an_error(hub: Hub, head: bytes) -> None:
    hub.by_key["oak_one"] = head
    push = await _add(await _db(_org(1, "oak_one")))
    assert push.delivered and push.note, "nobody knows whether it was taken"


async def test_an_addition_that_put_nobody_in_place_is_not_a_success(hub: Hub) -> None:
    hub.by_key["oak_one"] = {"data": {"synced": 0, "created": 0, "removed": 0, "skippedForSomeNewReason": [WHO]}}
    db = await _db(_org(1, "oak_one"))
    assert (await _add(db)).note
    assert (await orcahub_sync.push_removal(_org(1, "oak_one"), [], WHO)).note is None, "nobody to remove there is an answer"


# ── removals ───────────────────────────────────────────────────────────────────────────────────

async def test_a_removal_names_its_organization(hub: Hub) -> None:
    push = await orcahub_sync.push_removal(_org(1, "oak_one"), [], WHO)
    assert push == orcahub_sync.MemberPush(delivered=True)
    assert [body for _key, _url, body in hub.sent] == [{
        "organizationExternalId": "ext-1",
        "members": [{"email": WHO, "name": None, "role": "tenant", "action": "remove"}],
    }]


@pytest.mark.parametrize("answer, refused", [
    ({"data": {"synced": 0, "removed": 0, "errors": ["x"]}}, True),
    ({"data": {"synced": 0, "removed": 0, "skippedAdmins": ["x"]}}, True),
    (409, True), (401, True), (503, False), (b"", False),
], ids=["rule", "platform-admin", "wrong-key", "unknown-key", "down", "unreadable"])
async def test_a_refusal_is_told_apart_from_no_answer(hub: Hub, answer: Any, refused: bool) -> None:
    hub.by_key["oak_one"] = answer
    push = await orcahub_sync.push_removal(_org(1, "oak_one"), [], WHO)
    assert push.refused is refused and push.note
