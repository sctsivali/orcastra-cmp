"""Registering a server that is already registered under another Cluster ID is refused.

The id is typed, so it says nothing about the server. The address and the certificate it presents do.
Whoever is refused is not told the other cluster's name unless they already reach it, and only an
Administrator may register the server anyway.
"""

import asyncio
import threading
import types
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.models.cluster_access_models import ClusterViewer
from app.models.schemas import ClusterRegisterRequest
from app.routers import cluster_registration
from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.core.vault_client import VaultClientError
from app.services import same_server
from app.services.lxd_cert_manager import LXDCertificateManager, LXDCertManagerError
from app.services.lxd_certs import pinning
from app.services.task_journal.vocabulary import LOG_SUPPRESSED_ACTIONS
from tests._cluster_access_world import (
    ASKER, LOCAL, LONER, MEMBER, RUNNER, STRANGER, admin, user, world,
)
from tests._registered_servers import manager, MemoryVault, ROOT, Servers

LAB = "https://203.0.113.10:8443"
MEMBER_TWO = "https://203.0.113.11:8443"
ELSEWHERE = "https://203.0.113.99:8443"
CERT, OTHER_CERT = "a" * 64, "b" * 64


@pytest.fixture
def servers(monkeypatch):
    found = Servers(monkeypatch)
    found.answer(LAB, CERT)
    found.answer(MEMBER_TWO, CERT)
    found.answer(ELSEWHERE, OTHER_CERT)
    return found


@pytest.fixture
def vault():
    store = MemoryVault()
    store.add("lab", LAB, pin=CERT)
    return store


@pytest.fixture
def audits(monkeypatch):
    seen = []
    monkeypatch.setattr(cluster_registration.activity_logger, "log_activity", lambda **kw: seen.append(kw) or "event")
    return seen


@pytest.fixture
def register(monkeypatch, servers, vault, audits):
    """The whole register route over real rows, with the certificate and the caches left out."""
    async def _plan(*_a, **_k):
        return None

    async def _type(_endpoint):
        return None, None

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr(cluster_registration, "spend_registration_budget", lambda *_a, **_k: None)
    monkeypatch.setattr(cluster_registration, "_lifetime_plan", _plan)
    monkeypatch.setattr(cluster_registration, "detect_hypervisor_type_from_endpoint", _type)
    monkeypatch.setattr(cluster_registration.pending_certs, "record_current_superseded", _nothing)
    connections = types.SimpleNamespace(register_cluster=lambda _id: None)
    monkeypatch.setattr(
        "app.services.lxd_service.get_lxd_service", lambda: types.SimpleNamespace(connection_manager=connections)
    )
    monkeypatch.setattr("app.core.cache.get_cache_manager", lambda: None)
    monkeypatch.setattr("app.core.node_metadata.get_node_metadata_store", lambda: types.SimpleNamespace(
        set_node_display_name=lambda *_: None, set_node_type=lambda *_: None))
    monkeypatch.setattr(
        "app.services.lxd.registry.registered_cluster_ids", _registered_in(vault)
    )

    async def _register(db, who, cluster_id, endpoint, **fields):
        certs = manager(vault)
        monkeypatch.setattr(certs, "generate_and_store_certificate", lambda **_k: {"cert": "PEM", "lifetime": None})
        body = ClusterRegisterRequest(cluster_id=cluster_id, display_name="Andi's", endpoint=endpoint, **fields)
        return await cluster_registration.register_cluster(body, certs, None, who, db)

    return _register


def _registered_in(vault):
    async def _ids(*, fresh=False):
        return {name.rstrip("/") for name in vault.vault_list("")}

    return _ids


async def _refused(call):
    with pytest.raises(HTTPException) as caught:
        await call
    assert caught.value.status_code == 409, caught.value.detail
    assert caught.value.detail["error"] == "server_already_registered"
    return caught.value.detail


@pytest.mark.parametrize("endpoint", [LAB, MEMBER_TWO], ids=["same-address", "another-member"])
async def test_the_same_server_under_another_id_is_refused_and_nothing_is_written(register, vault, audits, endpoint) -> None:
    before = {path: dict(record) for path, record in vault.records.items()}
    detail = await _refused(register(await world(), user(STRANGER), "lab-new", endpoint))
    assert vault.records == before
    assert audits == []
    assert set(detail) == {"error", "message"}, "nothing says which cluster it is"
    assert "lab" not in detail["message"] and detail["message"].endswith(".")


async def test_an_address_is_recognized_when_the_server_does_not_answer(register, servers, vault) -> None:
    servers.certificates.clear()
    vault.add("lab", "https://Lab.Example.test:8443", pin=CERT)
    await _refused(register(await world(), user(STRANGER), "lab-new", "https://lab.example.test:8443/"))


async def test_a_server_that_was_never_trusted_is_recognized_by_what_it_presented(register, servers, vault) -> None:
    db = await world()
    await register(db, user(STRANGER), "first", ELSEWHERE)
    assert vault.metadata("first")[pinning.SEEN_FIELD] == OTHER_CERT
    assert "server_cert_fingerprint" not in vault.metadata("first"), "what registration saw is never a pin"
    servers.answer("https://203.0.113.98:8443", OTHER_CERT)
    await _refused(register(db, user(ASKER), "second", "https://203.0.113.98:8443"))


async def test_a_later_pin_replaces_what_registration_saw(register, servers, vault) -> None:
    """The certificate was replaced and pinned again: the old one names no server any more."""
    vault.add("lab", LAB, pin=CERT, **{
        pinning.SEEN_FIELD: OTHER_CERT, pinning.SEEN_AT_FIELD: "2026-11-01T00:00:00+00:00"})
    assert (await register(await world(), user(STRANGER), "new", ELSEWHERE)).success


async def test_a_cluster_that_moved_is_known_by_its_new_server(register, servers, vault) -> None:
    """The pin stays the old server's until an Administrator pins the new one."""
    db = await world()
    assert (await register(db, user(RUNNER), "lab", ELSEWHERE)).success
    servers.answer("https://203.0.113.98:8443", OTHER_CERT)
    await _refused(register(db, user(STRANGER), "twin", "https://203.0.113.98:8443"))
    assert (await register(db, user(STRANGER), "freed", LAB)).success


async def test_a_cluster_that_moved_to_a_silent_address_leaves_its_server_free(register, servers, vault) -> None:
    db = await world()
    assert (await register(db, user(RUNNER), "lab", "https://203.0.113.77:8443")).success
    assert (await register(db, user(STRANGER), "freed", LAB)).success


async def test_registering_it_again_while_it_is_down_forgets_nothing(register, servers, vault) -> None:
    del servers.certificates[LAB]
    db = await world()
    assert (await register(db, user(RUNNER), "lab", LAB)).success
    await _refused(register(db, user(STRANGER), "twin", MEMBER_TWO))


async def test_a_public_certificate_does_not_name_a_server(register, servers, vault) -> None:
    """A wildcard certificate can sit on several servers, so only the address counts."""
    one, two = "https://one.example.test", "https://two.example.test"
    vault.add("lab", one, pin=CERT, server_cert_trust="public-ca")
    servers.answer(two, CERT, public=True)
    db = await world()
    assert (await register(db, user(STRANGER), "two", two)).success
    assert not vault.metadata("two").get(pinning.SEEN_FIELD)
    await _refused(register(db, user(ASKER), "third", one))


async def test_a_public_certificate_seen_at_an_ip_address_does_not_either(register, servers, vault) -> None:
    """Pinned on first use there, because a public CA vouches for no private address."""
    vault.add("lab", LAB, pin=CERT)
    servers.answer(MEMBER_TWO, CERT, public=True)
    assert (await register(await world(), user(STRANGER), "two", MEMBER_TWO)).success


async def test_another_server_registers_as_before(register) -> None:
    assert (await register(await world(), user(STRANGER), "new", ELSEWHERE)).success


# ── who is told which cluster it is ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("email", [RUNNER, MEMBER])
async def test_someone_who_reaches_the_cluster_is_told_its_name(register, email) -> None:
    detail = await _refused(register(await world(), user(email), "lab-new", LAB, own_name=True))
    assert (detail["cluster_id"], detail["view_only"]) == ("lab", False)


async def test_a_viewer_is_told_its_name(register) -> None:
    db = await world()
    db.add(ClusterViewer(cluster_id="lab", registration_id="reg-lab", user_email=ASKER, organization_id=LOCAL,
                         granted_by=RUNNER))
    await db.commit()
    detail = await _refused(register(db, user(ASKER), "lab-new", LAB))
    assert (detail["cluster_id"], detail["view_only"]) == ("lab", True)


# ── a registration no server ever trusted ──────────────────────────────────────────────────────

SQUATTED = "https://203.0.113.200:8443"


@pytest.mark.parametrize("answers", [False, True], ids=["silent", "answering"])
async def test_an_address_someone_only_claimed_offers_no_way_to_them(register, servers, vault, answers) -> None:
    """Anyone can type an address. Sending its owner to whoever did would introduce them to an
    impostor, whose certificate they might then trust on their own server."""
    if answers:
        servers.answer(SQUATTED, "c" * 64)
    db = await world()
    await register(db, user(STRANGER), "squat", SQUATTED)
    # A pin only says that somebody dialed it.
    vault.metadata("squat").update({pinning.FINGERPRINT_FIELD: "c" * 64, pinning.TRUST_FIELD: "tofu"} if answers else {})
    detail = await _refused(register(db, user(ASKER), "mine", SQUATTED))
    assert set(detail) == {"error", "message", "unconfirmed"} and detail["unconfirmed"] is True
    assert "Administrator" in detail["message"] and "squat" not in str(detail)


async def test_moving_a_trusted_cluster_onto_someone_elses_address_is_a_claim_too(register, vault) -> None:
    db = await world()
    await register(db, user(RUNNER), "lab", SQUATTED)
    assert (await _refused(register(db, user(ASKER), "mine", SQUATTED)))["unconfirmed"] is True


@pytest.mark.parametrize("known", [
    {pinning.CONFIRMED_FIELD: OTHER_CERT}, {"clustered": False},
], ids=["recorded", "from-before-it-was-recorded"])
async def test_a_name_pointed_at_another_server_takes_no_trust_along(register, servers, vault, known) -> None:
    """The person's own server trusted them. The one their name leads to now never did."""
    alias = "https://alias.example.test:8443"
    vault.records.pop(f"{ROOT}/lab/metadata")
    db = await world()
    await register(db, user(STRANGER), "alias", alias)
    vault.add("alias", alias, pin=OTHER_CERT, trusted=False, **known)
    servers.answer(alias, CERT)
    assert (await register(db, user(STRANGER), "alias", alias)).success
    assert (await _refused(register(db, user(ASKER), "mine", LAB)))["unconfirmed"] is True


async def test_an_address_another_server_answers_at_now_takes_no_trust_along(register, servers) -> None:
    """The old server trusted them. Whoever runs the one that has its address today never did."""
    servers.answer(LAB, OTHER_CERT)
    assert (await _refused(register(await world(), user(ASKER), "mine", LAB)))["unconfirmed"] is True


async def test_a_renewed_public_certificate_keeps_the_trust(register, servers, vault) -> None:
    name = "https://lab.example.test:8443"
    vault.add("lab", name, pin=CERT, server_cert_trust="public-ca", **{
        pinning.CONFIRMED_FIELD: OTHER_CERT, pinning.PREVIOUS_FIELD: [{"fingerprint": OTHER_CERT}]})
    assert "unconfirmed" not in await _refused(register(await world(), user(ASKER), "mine", name))


async def test_their_own_unfinished_registration_is_named(register) -> None:
    db = await world()
    await register(db, user(RUNNER), "first-try", SQUATTED, own_name=True)
    detail = await _refused(register(db, user(RUNNER), "second-try", SQUATTED, own_name=True))
    assert (detail["cluster_id"], detail.get("unconfirmed")) == ("first-try", None)


async def test_an_administrator_reads_that_it_was_never_trusted(register) -> None:
    db = await world()
    await register(db, user(STRANGER), "squat", SQUATTED)
    detail = await _refused(register(db, admin(), "mine", SQUATTED))
    assert detail["same_as"] == [{"cluster_id": "squat", "by": "address", "trusted": False}]


async def test_who_registered_a_cluster_is_shown_to_the_people_who_reach_it(register, audits) -> None:
    """The row named the address as its host, which is nobody's cluster, so a teammate never saw it."""
    assert (await register(await world(), user(STRANGER), "mine", "https://203.0.113.77:8443")).success
    [row] = [a for a in audits if a["action"] == "cluster.register"]
    assert row["target_host"] == "mine" and row["details"]["endpoint"] == "https://203.0.113.77:8443"


async def test_a_certificate_that_could_not_be_issued_stays_with_administrators(register, audits, monkeypatch) -> None:
    """Its error names Vault mounts and roles, so the row must not reach the cluster's people."""
    in_a_thread = asyncio.to_thread

    async def no_role(call, *args, **kwargs):
        if "lifetime_plan" in kwargs:
            raise LXDCertManagerError("pki_lxd/issue/orcastra: unknown role")
        return await in_a_thread(call, *args, **kwargs)

    monkeypatch.setattr(cluster_registration.asyncio, "to_thread", no_role)
    answer = await register(await world(), user(STRANGER), "mine", "https://203.0.113.78:8443")
    [row] = [a for a in audits if a["action"] == "cluster.register"]
    assert not answer.success and "pki_lxd" not in answer.message
    assert row["result"] == "failure" and row["target_host"] != "mine"


# ── registering it anyway ──────────────────────────────────────────────────────────────────────

async def test_an_administrator_is_warned_and_may_register_it_anyway(register, vault, audits) -> None:
    db = await world()
    detail = await _refused(register(db, admin(), "clone", MEMBER_TWO))
    assert detail["same_as"] == [{"cluster_id": "lab", "by": "certificate", "trusted": True}]
    assert (await register(db, admin(), "clone", MEMBER_TWO, same_server_confirmed=True)).success
    assert vault.metadata("clone")["endpoint"] == MEMBER_TWO
    recorded = [a for a in audits if a["action"] == "cluster.register.same_server"]
    assert [(a["target_id"], a["details"]["same_as"]) for a in recorded] == [("clone", ["lab"])]
    # A record with a cluster on it reaches that cluster's people, who may not know the other one.
    assert recorded[0].get("target_host") is None
    assert "lab" not in str([a["details"] for a in audits if a["action"] == "cluster.register"])


async def test_an_administrator_is_told_an_address_from_a_certificate(register) -> None:
    detail = await _refused(register(await world(), admin(), "lab-new", LAB))
    assert detail["same_as"] == [{"cluster_id": "lab", "by": "address", "trusted": True}]


@pytest.mark.parametrize("email", [STRANGER, RUNNER])
async def test_a_partner_cannot_confirm_it(register, vault, email) -> None:
    await _refused(register(await world(), user(email), "lab-new", LAB, own_name=True, same_server_confirmed=True))
    assert "lab-new" not in str(vault.records)


# ── registering one's own cluster again ────────────────────────────────────────────────────────

async def test_the_owner_moves_a_cluster_to_a_new_address(register, vault) -> None:
    assert (await register(await world(), user(RUNNER), "lab", ELSEWHERE)).success
    assert vault.metadata("lab")["endpoint"] == ELSEWHERE


async def test_the_owner_cannot_move_it_onto_another_cluster(register, vault) -> None:
    vault.add("synced", ELSEWHERE, pin=OTHER_CERT)
    detail = await _refused(register(await world(), user(RUNNER), "lab", ELSEWHERE))
    assert "cluster_id" not in detail and "synced" not in str(detail)
    assert vault.metadata("lab")["endpoint"] == LAB


async def test_a_copy_an_administrator_let_in_can_be_registered_again(register, vault) -> None:
    """Its owner would otherwise need an Administrator each time."""
    vault.add("alone", MEMBER_TWO, pin=CERT)
    assert (await register(await world(), user(LONER), "alone", MEMBER_TWO)).success


async def test_an_alias_cannot_be_moved_onto_the_server_it_shadows(register, servers, vault) -> None:
    """A silent name registers, starts answering as `lab`, and picks up its pin without any trust."""
    alias = "https://alias.example.test:8443"
    db = await world()
    await register(db, user(STRANGER), "alias", alias)
    vault.metadata("alias").update({pinning.FINGERPRINT_FIELD: CERT, pinning.TRUST_FIELD: "tofu",
                                    pinning.PINNED_AT_FIELD: "2999-01-01T00:00:00+00:00"})
    await _refused(register(db, user(STRANGER), "alias", MEMBER_TWO))


# ── what cannot be read ────────────────────────────────────────────────────────────────────────

async def test_a_record_that_cannot_be_read_registers_nothing(register, vault) -> None:
    """Treating it as a different server would let the duplicate in during a Vault fault."""
    vault.unreadable = "lab/metadata"
    with pytest.raises(HTTPException) as caught:
        await register(await world(), user(STRANGER), "new", ELSEWHERE)
    assert caught.value.status_code == 503
    assert "new/metadata" not in str(vault.records)


async def test_a_registry_known_only_from_memory_registers_nothing(register, vault, monkeypatch) -> None:
    """The last list that was read may lack the server registered since."""
    def _lost(*_a, **_k):
        raise VaultClientError("Vault list failed: 503", status_code=503)

    async def _last_known(*, fresh=False):
        return frozenset({"lab"})

    monkeypatch.setattr(vault, "vault_list", _lost)
    monkeypatch.setattr("app.services.lxd.registry.registered_cluster_ids", _last_known)
    with pytest.raises(HTTPException) as caught:
        await register(await world(), user(STRANGER), "new", ELSEWHERE)
    assert caught.value.status_code == 503
    assert "new/metadata" not in str(vault.records)


async def test_a_registry_entry_without_a_record_is_no_server(register, vault) -> None:
    vault.records["secret/data/clusters/half-gone/secrets"] = {}
    assert (await register(await world(), user(STRANGER), "new", ELSEWHERE)).success


async def test_one_person_cannot_fill_the_pool_that_looks_at_servers(register, monkeypatch) -> None:
    def _full(*_a, **_k):
        raise BlockingPoolFull("registration.server", 1)

    monkeypatch.setattr(same_server, "run_blocking", _full)
    with pytest.raises(HTTPException) as caught:
        await register(await world(), user(STRANGER), "new", ELSEWHERE)
    assert caught.value.status_code == 503


async def test_a_name_that_takes_too_long_counts_as_silent(register, vault, monkeypatch) -> None:
    async def _late(*_a, **_k):
        raise BlockingTimeout("registration.server", 1.0)

    monkeypatch.setattr(same_server, "run_blocking", _late)
    db = await world()
    await _refused(register(db, user(STRANGER), "twin", LAB))
    assert (await register(db, user(STRANGER), "new", ELSEWHERE)).success


def test_a_name_with_many_addresses_gets_one_deadline(monkeypatch) -> None:
    """Whoever types the name decides how many addresses it has."""
    clock = [0.0]
    dialed = []

    class _Silent:
        def __init__(self, *_a): pass
        def settimeout(self, seconds): self.seconds = seconds
        def connect(self, address):
            dialed.append(address)
            clock[0] += self.seconds
            raise TimeoutError()
        def close(self): pass

    monkeypatch.setattr(pinning.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(pinning.socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", (f"203.0.113.{n}", 8443)) for n in range(40)])
    monkeypatch.setattr(pinning.socket, "socket", _Silent)
    assert pinning.fetch_server_fingerprint("https://many.example.test:8443", total=5) is None
    assert clock[0] <= 5 and len(dialed) >= 2, "a dead first address leaves time for the next"


def test_a_vault_read_never_reaches_the_log_a_person_reads() -> None:
    """Recognizing a server reads every cluster's record in the name of whoever registers."""
    assert "vault.secret.read" in LOG_SUPPRESSED_ACTIONS


def test_an_address_reads_the_same_however_it_is_written() -> None:
    same = {pinning.endpoint_address(e) for e in (
        "https://Lab.Example.test", "https://lab.example.test:443", "https://lab.example.test.:443/")}
    assert same == {"lab.example.test:443"}
    assert pinning.endpoint_address("https://lab.example.test:8443") not in same


@pytest.mark.parametrize("before", [{}, {"type": "LXD", "clustered": False}], ids=["first-answer", "nothing-else-changed"])
def test_the_trust_check_records_which_server_trusted_it(vault, monkeypatch, before) -> None:
    from app.core import node_metadata
    from app.routers import cluster_registration
    from app.services import lxd_service
    from app.services.lxd_certs.types import ConnectionProbe

    vault.add("fresh", ELSEWHERE, trusted=False, **before)
    environment = {"server": "lxd", "server_name": "fresh", "server_clustered": False}
    client = types.SimpleNamespace(api=types.SimpleNamespace(get=lambda: types.SimpleNamespace(
        json=lambda: {"metadata": {"environment": environment}})))
    monkeypatch.setattr(node_metadata, "get_node_metadata_store", lambda: types.SimpleNamespace(set_node_type=lambda *_a: None))
    monkeypatch.setattr(lxd_service, "get_lxd_service", lambda: (_ for _ in ()).throw(RuntimeError("no fleet here")))
    monkeypatch.setattr(cluster_registration, "get_settings", lambda: types.SimpleNamespace(vault_clusters_path=ROOT))
    certs = types.SimpleNamespace(
        vault=vault, connect_with_vault_cert=lambda *_a, **_k: client,
        probe_connection=lambda *_a, identify, **_k: ConnectionProbe(True, True, "", OTHER_CERT if identify else None),
    )
    assert cluster_registration._authenticate_cluster("fresh", certs).authenticated
    assert vault.metadata("fresh")[pinning.CONFIRMED_FIELD] == OTHER_CERT


async def test_a_registration_that_died_halfway_does_not_block_the_server(register, vault) -> None:
    """Vault kept the record, the database rolled back, and nobody holds the cluster."""
    vault.add("half", ELSEWHERE, trusted=False, **{pinning.SEEN_FIELD: OTHER_CERT})
    assert (await register(await world(), user(STRANGER), "second-try", ELSEWHERE)).success


async def test_reading_the_registered_servers_has_one_deadline(register, vault, monkeypatch) -> None:
    """A slow Vault would otherwise hold the lock on this server for every record in turn."""
    monkeypatch.setattr(same_server, "READ_SECONDS", 0.05)
    release = threading.Event()
    monkeypatch.setattr(LXDCertificateManager, "stored_metadata", lambda *_a: release.wait(5) and {})
    try:
        with pytest.raises(HTTPException) as caught:
            await asyncio.wait_for(register(await world(), user(STRANGER), "new", ELSEWHERE), 2)
    finally:
        release.set()
    assert caught.value.status_code == 503


# ── what a stored record says about its server ─────────────────────────────────────────────────
def _record(**fields):
    return {"endpoint": LAB, pinning.FINGERPRINT_FIELD: CERT, pinning.TRUST_FIELD: "tofu",
            pinning.PINNED_AT_FIELD: "2026-12-01T00:00:00+00:00", **fields}


@pytest.mark.parametrize("record, certificate, trusted", [
    pytest.param(_record(clustered=False), CERT, True, id="trusted before the confirmation was stored"),
    pytest.param(_record(), CERT, False, id="never answered"),
    pytest.param(_record(clustered=True, **{pinning.CONFIRMED_FIELD: OTHER_CERT}), CERT, False,
                 id="another certificate was confirmed"),
    pytest.param({"endpoint": LAB, "clustered": False}, None, False, id="no certificate on record"),
    pytest.param(_record(**{pinning.TRUST_FIELD: pinning.TRUST_PUBLIC_CA, pinning.CONFIRMED_FIELD: CERT}), None, True,
                 id="a public certificate may cover many servers, so it names none"),
])
def test_a_record_says_which_server_it_is_and_whether_it_trusted_us(record, certificate, trusted) -> None:
    known = same_server._stored(record)
    assert (known.certificate, known.trusted) == (certificate, trusted)


def test_a_trusted_server_that_is_down_is_still_the_trusted_one() -> None:
    down = same_server.Server(pinning.endpoint_address(LAB))
    assert same_server._match("lab", down, same_server._stored(_record(clustered=False))).trusted


async def test_before_registrations_were_recorded_every_record_counts(register, vault) -> None:
    """Until the first start has written them down, a cluster without one may be somebody's."""
    from app.models.cluster_registration_models import ClusterRegistration, ClusterRegistrationAdoption
    from app.models.db_models import OrganizationCluster

    db = await world()
    for row in (await db.get(ClusterRegistrationAdoption, 1), await db.get(ClusterRegistration, "reg-lab")):
        if row is not None:
            await db.delete(row)
    await db.execute(ClusterRegistration.__table__.delete().where(ClusterRegistration.cluster_id == "lab"))
    await db.execute(OrganizationCluster.__table__.delete().where(OrganizationCluster.cluster_id == "lab"))
    await db.commit()
    assert await same_server._still_somebodys(db, ["lab"]) == {"lab"}


async def test_a_registration_that_ended_holds_no_server() -> None:
    from app.models.cluster_registration_models import ClusterRegistration
    from app.models.db_models import OrganizationCluster

    db = await world()
    registration = await db.scalar(select(ClusterRegistration).where(ClusterRegistration.cluster_id == "lab"))
    await db.execute(delete(OrganizationCluster).where(OrganizationCluster.cluster_id == "lab"))
    await db.commit()
    assert await same_server._still_somebodys(db, ["lab"]) == {"lab"}, "registered, with nobody's name on it"
    registration.ended_at = datetime.now(timezone.utc)
    await db.commit()
    assert await same_server._still_somebodys(db, ["lab"]) == set()


async def test_a_server_somebody_else_is_registering_right_now_is_busy(monkeypatch) -> None:
    async def _held(*_a, **_k):
        return False

    monkeypatch.setattr(same_server, "take_advisory_lock", _held)
    monkeypatch.setattr(same_server, "_dialect_name", lambda _db: "postgresql")
    with pytest.raises(HTTPException) as refused:
        await same_server.hold(await world(), same_server.Server(pinning.endpoint_address(LAB), CERT))
    assert refused.value.status_code == 503 and refused.value.detail["error"] == "server_registration_busy"
