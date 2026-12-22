"""LXD's sentence names pools, members and paths: a Tenant reads a plain reason instead."""

import contextvars
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.core import org_scope  # noqa: E402
from app.core.lxd_errors import lxd_http_error  # noqa: E402
from app.core.tenant_errors import TENANT_REFUSAL, cluster_refusal_text  # noqa: E402
from app.routers.break_glass import _to_response  # noqa: E402
from app.routers.tenant_access import AssignmentResponse, PolicyResponse  # noqa: E402
from app.services.instance_refusal import instance_refusal  # noqa: E402
from app.services.lxd_ws import SessionSetupError  # noqa: E402
from app.services.snapshots.restore_plan import project_limits_refusal  # noqa: E402
from app.services.lxd.exceptions import InstanceRefusedError, LXDOperationError  # noqa: E402

DAEMON = 'Failed to mount pool "tank" on node-2: /var/lib/lxd/storage-pools/tank'
STAFF = "staff@provider.test"
APP = Path(__file__).resolve().parents[1] / "app"


def _as(tier: str, call):
    def run():
        org_scope._allowed_clusters_var.set(None if tier == "admin" else {"c1"})
        org_scope._tenant_acl_var.set({} if tier == "tenant" else None)
        return call()

    return contextvars.copy_context().run(run)


@pytest.mark.parametrize("tier", ["admin", "partner"])
def test_who_runs_the_cluster_reads_the_daemons_reason(tier: str) -> None:
    assert "tank" in _as(tier, lambda: cluster_refusal_text(DAEMON))
    assert "tank" in _as(tier, lambda: instance_refusal(LXDOperationError(DAEMON), "web", "c1")).detail


@pytest.mark.parametrize("raw,expected", [
    (DAEMON, TENANT_REFUSAL),
    ('Instance is busy running a "create" operation on node-2', "Another operation"),
    ('pool "tank": no space left on device', "not enough storage space"),
    ("The instance is already running", "already running"),
    ("The instance is already stopped", "not running"),
    (None, TENANT_REFUSAL),
])
def test_a_tenant_reads_what_it_can_act_on(raw, expected: str) -> None:
    text = _as("tenant", lambda: cluster_refusal_text(raw))
    assert expected in text and "tank" not in text and "node-2" not in text


@pytest.mark.parametrize("raw,status", [(DAEMON, 400), ("Volume is in use on node-2", 409), ("x not found on tank", 404)])
def test_the_status_is_the_same_for_every_role(raw: str, status: int) -> None:
    for tier in ("admin", "partner", "tenant"):
        assert _as(tier, lambda: lxd_http_error(Exception(raw), "Instance", "web")).status_code == status
    assert "tank" not in _as("tenant", lambda: lxd_http_error(Exception(raw), "Instance", "web")).detail


def test_the_dashboards_own_refusal_and_a_missing_instance_stay_readable() -> None:
    own = _as("tenant", lambda: instance_refusal(InstanceRefusedError("frozen by billing policy"), "web", "c1"))
    assert (own.status_code, own.detail) == (400, "frozen by billing policy")
    gone = _as("tenant", lambda: instance_refusal(LXDOperationError("web not found in /tank"), "web", "c1"))
    assert (gone.status_code, gone.detail) == (404, "Instance web not found on c1")


def test_a_tenant_is_told_of_the_access_and_not_who_had_it() -> None:
    now = datetime.now(timezone.utc)
    grant = SimpleNamespace(id=1, admin_email=STAFF, api_key_id="oak_1", cluster_id="c1", target_organization_id=6,
                            target_org_slug="acme", reason="disk repair", ticket_ref="T-1", status="active",
                            created_by=STAFF, created_at=now, expires_at=now, revoked_at=now, revoked_by=STAFF)
    body = _as("tenant", lambda: _to_response(grant)).model_dump_json()
    assert STAFF not in body and "oak_1" not in body and "disk repair" in body and "T-1" in body
    assert STAFF in _as("partner", lambda: _to_response(grant)).model_dump_json()


@pytest.mark.parametrize("model,field", [(PolicyResponse, "created_by"), (AssignmentResponse, "assigned_by")])
def test_a_hidden_author_is_a_valid_answer(model, field: str) -> None:
    assert not model.model_fields[field].is_required() and model.model_fields[field].default is None


def test_a_refused_session_gives_a_tenant_no_daemon_text() -> None:
    refused = SessionSetupError("The cluster refused the shell", retryable=False, daemon=DAEMON)
    assert "tank" in str(refused), "the server log keeps the cause"
    assert "tank" in _as("partner", lambda: refused.told_to(False))
    told = _as("tenant", lambda: refused.told_to(False))
    assert told == f"The cluster refused the shell: {TENANT_REFUSAL}"
    assert "tank" not in _as("admin", lambda: refused.told_to(True)), "a console link's customer"


def test_a_restore_refused_by_project_limits_sends_a_tenant_to_its_provider() -> None:
    raw = 'Changing "volatile.uuid" on instance "web" in project "acme" is forbidden'
    told = _as("tenant", lambda: project_limits_refusal(raw, "acme"))
    assert told["error"] == "restore_refused_by_project_limits" and "lxd_error" not in told
    assert "provider" in told["message"]
    assert _as("partner", lambda: project_limits_refusal(raw, "acme"))["lxd_error"] == raw


# Refusals a route words itself or raises only for Partner and Admin: this list may only shrink.
RAW_4XX = {
    "archive.py": 1, "branding.py": 1, "instance_mobility.py": 2, "instance_snapshots.py": 2, "instances.py": 2,
    "migrations.py": 3, "networks.py": 2, "nodes.py": 3, "organization_branding.py": 2, "organizations.py": 2,
    "profiles.py": 1, "projects.py": 4, "tags.py": 5, "user_preferences.py": 1,
}


def test_no_new_client_error_is_built_from_an_exception() -> None:
    shape = re.compile(r"HTTPException\((?:(?!HTTPException).){0,160}?detail=(?:str\((?:e|exc|err)\)|f\"[^\"\n]*\{(?:str\()?(?:e|exc|err)\)?\})", re.S)
    found = {}
    for path in sorted((APP / "routers").glob("*.py")):
        count = sum(1 for m in shape.finditer(path.read_text()) if re.search(r"status_code=(?:4\d\d|status\.HTTP_4)", m.group(0)))
        if count:
            found[path.name] = count
    assert found == RAW_4XX
