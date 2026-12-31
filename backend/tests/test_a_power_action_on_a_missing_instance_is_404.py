"""Stop and Restart answer an instance that is gone, or a refusal, the way Start does.

The instance can be deleted behind the page (on the cluster, or by another person), and then the
service says it was not found. That is a 404 the page can explain, not a server fault.
"""

import pytest
from pylxd import exceptions as lxd_exceptions

from app.services.lxd import instance as instance_module
from tests.test_authorization_and_action_name_the_same_project import HOST, NAME, _app

ACTIONS = ["start", "stop", "restart"]


class _Refusal:
    def __init__(self, text: str, status_code: int = 400):
        self.status_code = status_code
        self.content = text.encode()
        self._text = text

    def json(self):
        return {"error": self._text}


def _instance(status="Running", refusal=None):
    def act(self, **kwargs):
        if refusal is not None:
            raise lxd_exceptions.LXDAPIException(_Refusal(refusal))

    return type("Instance", (), {
        "name": NAME, "status": status, "type": "container", "start": act, "stop": act,
        "restart": act, "sync": lambda self, **k: None,
    })()


@pytest.fixture
def rows(monkeypatch):
    from app.routers import instances

    recorded = []
    monkeypatch.setattr(instances.activity_logger, "log_activity", lambda **k: recorded.append(k))
    return recorded


def _post(monkeypatch, action, found, project="default"):
    monkeypatch.setattr(
        instance_module, "find_instance_in_projects", lambda client, name, project=None: found
    )
    client = _app(None, False, None)
    try:
        return client.post(f"/instances/{NAME}/{action}", json={"host": HOST, "project": project})
    finally:
        client._cleanup()


@pytest.mark.parametrize("action", ACTIONS)
def test_an_instance_deleted_behind_the_page_is_404(action, monkeypatch, rows):
    response = _post(monkeypatch, action, (None, None))

    assert response.status_code == 404, response.text
    assert NAME in response.json()["detail"]
    assert [r["result"] for r in rows if r["action"] == f"instance.{action}"] == ["failure"]


@pytest.mark.parametrize("action", ["stop", "restart"])
def test_an_instance_busy_with_another_operation_is_409(action, monkeypatch, rows):
    busy = _instance(refusal='Instance is busy running a "create" operation')
    monkeypatch.setattr(
        instance_module.InstanceManager, "_rebind_for_wait",
        lambda self, instance, host, project, timeout: instance,
    )

    response = _post(monkeypatch, action, (busy, "default"))

    assert response.status_code == 409, response.text
    assert [r["result"] for r in rows if r["action"] == f"instance.{action}"] == ["failure"]


@pytest.mark.parametrize("action", ["start", "restart"])
def test_a_frozen_instance_keeps_the_billing_sentence(action, monkeypatch, rows):
    response = _post(monkeypatch, action, (_instance(status="Frozen"), "default"))

    assert response.status_code == 400, response.text
    assert "billing" in response.json()["detail"]
