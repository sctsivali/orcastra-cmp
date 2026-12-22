"""The activity log names the real actor, in plain words, and keeps server-side text on the server.

A reconnect runs under whichever request needed the cluster. Recorded as that person's action, with
urllib3's error text, it put a cluster's address in a person's own activity. Stored lines keep the
text they were written with, so the reading side is tested with that text.
"""

import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from sqlalchemy import create_engine, text  # noqa: E402

from app.core import task_scope  # noqa: E402
from app.core.request_context import RequestContext, set_request_context  # noqa: E402
from app.models.task_journal_models import ClusterLog  # noqa: E402
from app.services import activity_logger as activity_module  # noqa: E402
from app.services.activity_catalogue import (  # noqa: E402
    ACTION_CATEGORIES,
    CONNECTION_ACTIONS,
    PLUMBING_ACTIONS,
)
from app.services.task_journal import present, sink_mapping, wording  # noqa: E402
from app.services.task_journal.vocabulary import (  # noqa: E402
    ACTION_DESCRIPTIONS,
    LOG_SUPPRESSED_ACTIONS,
    SUPPRESSED_ACTIONS,
)

ME = "ops@example.test"
THEM = "staff@provider.test"
APP = Path(__file__).resolve().parents[1] / "app"

POOL = "HTTPSConnectionPool(host='192.0.2.10', port=8443)"
STORED_ERRORS = {
    f'{POOL}: Max retries exceeded with url: /1.0 (Caused by ReadTimeoutError("{POOL}: Read timed out. (read timeout=3)"))':
        "the cluster did not answer in time",
    f"{POOL}: Max retries exceeded with url: /1.0 (Caused by ConnectTimeoutError(<HTTPSConnection(host='192.0.2.10', "
    "port=8443) at 0x7c18b854b650>, 'Connection to 192.0.2.10 timed out. (connect timeout=3)'))":
        "the cluster could not be reached in time",
    f"{POOL}: Max retries exceeded with url: /1.0 (Caused by NewConnectionError('<urllib3.connection.HTTPSConnection "
    "object at 0x7f1>: Failed to establish a new connection: [Errno 111] Connection refused'))":
        "the cluster could not be reached",
    f'{POOL}: Max retries exceeded with url: /1.0 (Caused by SSLError(SSLEOFError(8, "EOF")))':
        "the secure connection to the cluster failed",
    # What the sanitizer leaves of the same text on a line written after it learned these shapes.
    '[redacted]: Max retries exceeded with url: /1.0 (Caused by ReadTimeoutError("[redacted]: Read timed out."))':
        "the cluster did not answer in time",
    # Cut at the stored length.
    f"{POOL}: Max retries exceeded with url: [redacted]?recursion=1 (Caused by ReadTimeoutError(\"{POOL}: Read timed out. (rea":
        "the cluster did not answer in time",
}


def _line(**overrides):
    row = {
        "id": 1, "ts": "2026-12-22T00:00:00+00:00", "kind": "audit", "severity": "info",
        "cluster_id": "c1", "project": "cust-a", "resource_type": "instance", "resource_name": "web-01",
        "action": "vm.start", "message": "Vm start web-01", "actor_email": ME, "actor_role": "tenant",
        "actor_kind": "user", "result": "success", "request_id": "req-1",
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize("tier", ["admin", "partner"])
@pytest.mark.parametrize("stored,phrase", STORED_ERRORS.items())
def test_a_stored_connection_error_reads_as_one_sentence(stored: str, phrase: str, tier: str) -> None:
    row = _line(action="network.create", result="failure", message=f"Creating network br1: {stored}")
    out = present.log_row(row, tier=tier, caller_email=ME)["message"]
    assert out == f"Creating network br1: {phrase}"
    assert wording.error_text(stored, tier=tier) == phrase


def test_an_error_that_is_not_a_transport_failure_is_kept_for_an_operator() -> None:
    row = _line(action="network.create", result="failure", message="Creating network br1: The network already exists")
    assert present.log_row(row, tier="partner", caller_email=ME)["message"].endswith("The network already exists")


def test_a_tenant_learns_that_it_failed_and_not_why() -> None:
    secret = 'Failed to run: zfs snapshot tank/containers/web-01: pool "tank" on member node-2'
    out = present.log_row(
        _line(action="instance.rebuild", result="failure", message=f"Rebuilding instance web-01: {secret}"),
        tier="tenant", caller_email=ME,
    )
    assert out["message"].endswith("web-01: did not finish")
    assert "tank" not in str(out)
    assert wording.error_text(secret, tier="tenant") == wording.TENANT_TASK_ERROR
    assert wording.error_text(None, tier="tenant") is None
    warning = present.log_row(_line(kind="warning", result=None, message=secret), tier="tenant", caller_email=ME)
    assert "tank" not in str(warning)


@pytest.mark.parametrize("stored,action,shown", [
    ("Vm start web-01", "vm.start", "Starting instance web-01"),
    ("Lxd group create web-01", "lxd.group.create", "Creating cluster access group web-01"),
    ("Rbac access denied [redacted]: denied", "rbac.access_denied", "Access refused: denied"),
    ("Vault kv put secret[redacted]", "vault.kv.put", "Writing to Vault"),
    ("Starting instance web-01", "instance.start", "Starting instance web-01"),
])
def test_an_old_line_reads_like_a_new_one(stored: str, action: str, shown: str) -> None:
    result = "denied" if stored.endswith("denied") else "success"
    for tier in ("admin", "partner", "tenant"):
        row = _line(action=action, message=stored, result=result)
        assert present.log_row(row, tier=tier, caller_email=ME)["message"] == shown


def test_every_recorded_action_has_wording() -> None:
    literal = set()
    for path in APP.rglob("*.py"):
        literal |= set(re.findall(r'action\s*=\s*"([a-z_]+(?:\.[a-z_]+)+)"', path.read_text()))
    assert len(literal) > 50, "the scan found too few actions to mean anything"
    silent = SUPPRESSED_ACTIONS | LOG_SUPPRESSED_ACTIONS
    missing = sorted((literal | set(ACTION_CATEGORIES)) - silent - set(ACTION_DESCRIPTIONS))
    assert not missing, f"add these to services/task_journal/action_wording.py: {missing}"


# -- who acted ---------------------------------------------------------------------------------

@pytest.mark.parametrize("kind,role,label", [
    ("user", "partner", "Your provider"),
    ("user", "admin", "Your provider"),
    ("user", "role_admin", "Your provider"),
    ("user", "integration", "Your provider"),
    ("user", "tenant", "Another user"),
    ("user", None, "Another user"),
    ("api_key", None, "Your provider"),
    ("external", None, "Your provider"),
    ("system", None, None),
])
def test_a_tenant_reads_a_label_for_everyone_else(kind, role, label) -> None:
    out = present.log_row(
        _line(actor_email=THEM, actor_role=role, actor_kind=kind, api_key_id="oak_1"), tier="tenant", caller_email=ME
    )
    assert out["actor_label"] == label
    assert out["actor_email"] is None and out["actor_role"] is None
    assert out["api_key_id"] is None and out["request_id"] is None


def test_a_person_still_reads_their_own_name_whatever_its_case() -> None:
    out = present.log_row(_line(actor_email=ME.upper()), tier="tenant", caller_email=ME)
    assert out["actor_email"] == ME.upper() and out["actor_label"] is None and out["request_id"] == "req-1"


@pytest.mark.parametrize("tier", ["admin", "partner"])
def test_an_operator_reads_every_name(tier: str) -> None:
    out = present.log_row(_line(actor_email=THEM, actor_role="partner"), tier=tier, caller_email=ME)
    assert out["actor_email"] == THEM and out["actor_label"] is None


def test_a_tenant_with_no_address_owns_no_line() -> None:
    out = present.log_row(_line(actor_email=None, actor_role="partner"), tier="tenant", caller_email=None)
    assert out["actor_label"] == "Your provider"


# -- the reconnect record ------------------------------------------------------------------------

def test_a_system_record_names_nobody_and_keeps_the_request(monkeypatch) -> None:
    offered = []

    class Sink:
        def offer(self, record):
            offered.append(record)

    monkeypatch.setattr("app.services.task_journal.sink.get_journal_sink", lambda: Sink())
    set_request_context(RequestContext(request_id="req-9", user_id=ME, user_role="partner"))
    try:
        for system in (True, False):
            activity_module.get_activity_logger().log_activity(
                action="lxd.connection.reconnect", target_type="cluster", target_id="c1", target_host="c1",
                result="failure", error_message="read timed out", system=system,
            )
    finally:
        set_request_context(None)
    by_system, by_person = (sink_mapping.record_to_log_row(record) for record in offered)
    assert by_system["actor_email"] is None and by_system["actor_kind"] == "system"
    assert by_system["request_id"] == "req-9" and by_system["cluster_id"] == "c1"
    assert by_system["message"] == "Reconnecting to cluster c1: read timed out"
    assert by_person["actor_email"] == ME


def test_the_connection_manager_records_its_own_dials_as_system_actions() -> None:
    source = (APP / "services" / "lxd" / "connection.py").read_text()
    for action in ("lxd.connection.establish", "lxd.connection.reconnect"):
        for call in source.split(f'action="{action}"')[1:]:
            body = call.split("\n                )", 1)[0]
            assert "system=True" in body and "target_host=cluster_id" in body, action
            assert "str(e)" not in body, action


# -- scope and search ------------------------------------------------------------------------------

LINES = [
    {"id": 1, "kind": "audit", "action": "lxd.connection.reconnect", "actor_email": ME, "message": "x"},
    {"id": 2, "kind": "audit", "action": "lxd.connection.reconnect", "actor_email": ME, "message": "x",
     "cluster_id": "c1", "resource_type": "cluster", "resource_name": "c1"},
    {"id": 3, "kind": "audit", "action": "auth.login", "actor_email": ME, "message": "x"},
    {"id": 4, "kind": "audit", "action": "vm.start", "actor_email": THEM, "message": "failed on pool tank",
     "cluster_id": "c1", "project": "cust-a", "resource_type": "instance", "resource_name": "web-01", "result": "failure"},
    {"id": 5, "kind": "audit", "action": "vm.start", "actor_email": THEM, "message": "Vm start tank-app",
     "cluster_id": "c1", "project": "cust-a", "resource_type": "instance", "resource_name": "tank-app", "result": "success"},
    {"id": 6, "kind": "warning", "action": "warning.x", "message": "pool tank unavailable",
     "cluster_id": "c1", "project": "cust-a", "resource_type": "instance", "resource_name": "web-01"},
    {"id": 7, "kind": "lifecycle", "action": "instance-started", "message": "Instance tank-app started",
     "cluster_id": "c1", "project": "cust-a", "resource_type": "instance", "resource_name": "tank-app"},
]
FIELDS = ("id", "kind", "action", "actor_email", "message", "cluster_id", "project", "resource_type",
          "resource_name", "result")


@pytest.fixture(scope="module")
def engine():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE cluster_log ({', '.join(FIELDS)})"))
        conn.execute(
            text(f"INSERT INTO cluster_log ({', '.join(FIELDS)}) VALUES ({', '.join(':' + f for f in FIELDS)})"),
            [{field: line.get(field) for field in FIELDS} for line in LINES],
        )
    return engine


def _selected(engine, *conditions):
    from sqlalchemy import select

    with engine.connect() as conn:
        return {row[0] for row in conn.execute(select(ClusterLog.id).where(*conditions))}


def _as(monkeypatch, *, clusters, acl=None):
    monkeypatch.setattr(task_scope, "get_current_allowed_clusters", lambda: clusters)
    monkeypatch.setattr(task_scope, "get_tenant_acl", lambda: acl)
    monkeypatch.setattr(task_scope, "visible_projects_for", lambda cluster: None)
    monkeypatch.setattr(task_scope, "project_is_visible", lambda cluster, project: True)
    monkeypatch.setattr(task_scope, "tenant_acl_active", lambda: acl is not None)
    monkeypatch.setattr(task_scope, "check_tenant_permission", lambda *args: True)


def test_a_connection_line_reaches_admin_alone(engine, monkeypatch) -> None:
    acl = {"c1": {("*", "*"): {"view"}}}
    for clusters, tenant_acl, expected in (
        (None, None, {1, 2, 3, 4, 5, 6, 7}), ({"c1"}, None, {3, 4, 5, 6, 7}), ({"c1"}, acl, {3, 4, 5, 6, 7}),
    ):
        _as(monkeypatch, clusters=clusters, acl=tenant_acl)
        assert _selected(engine, *task_scope.log_conditions(ClusterLog, caller_email=ME)) == expected
        judged = {line["id"] for line in LINES if task_scope.log_is_visible(line, caller_email=ME)}
        assert judged == expected
        if clusters:
            # The same rule holds for a caller without an address.
            assert not {1, 2} & _selected(engine, *task_scope.log_conditions(ClusterLog, caller_email=None))


def test_a_tenant_search_never_confirms_text_it_does_not_read(engine, monkeypatch) -> None:
    _as(monkeypatch, clusters={"c1"}, acl={"c1": {("*", "*"): {"view"}}})
    assert _selected(engine, task_scope.log_text_match(ClusterLog, "%tank%")) == {5, 7}
    # A line whose text is withheld is still found by the instance it is about.
    withheld = {line["id"] for line in LINES if wording.is_provider_text(line) and "web" in (line.get("resource_name") or "")}
    assert withheld and withheld <= _selected(engine, task_scope.log_text_match(ClusterLog, "%web%"))
    # Every line the search may match by its message is one the presenter shows as stored.
    for line in LINES:
        if wording.is_provider_text(line):
            assert line["id"] not in _selected(engine, task_scope.log_text_match(ClusterLog, "%pool tank%"))
    _as(monkeypatch, clusters={"c1"})
    assert _selected(engine, task_scope.log_text_match(ClusterLog, "%tank%")) == {4, 5, 6, 7}


def test_a_tenant_cannot_ask_whether_someone_else_acted(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.routers import tasks

    user = SimpleNamespace(email=ME)
    monkeypatch.setattr(tasks, "caller_tier", lambda: "tenant")
    assert tasks.actor_email_filter(THEM, user) == tasks.NOBODY
    assert tasks.actor_email_filter(ME.upper(), user) == ME.upper()
    assert tasks.actor_email_filter("me", user) == ME
    assert tasks.actor_email_filter(None, user) is None
    monkeypatch.setattr(tasks, "caller_tier", lambda: "partner")
    assert tasks.actor_email_filter(THEM, user) == THEM


def test_plumbing_is_left_out_of_a_persons_own_activity() -> None:
    assert CONNECTION_ACTIONS < PLUMBING_ACTIONS
    source = (APP / "routers" / "cluster_log.py").read_text()
    assert re.search(r'if actor == "me":.*?notin_\(sorted\(PLUMBING_ACTIONS\)\)', source, re.S)
