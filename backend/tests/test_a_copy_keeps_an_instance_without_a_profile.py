"""A copy or a move of an instance that uses no profile must not give it one."""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.services.lxd import mobility  # noqa: E402

SOURCE = {
    "type": "container", "architecture": "x86_64", "config": {},
    "devices": {"root": {"type": "disk", "path": "/", "pool": "fast"}},
}


class _Instances:
    def __init__(self, record):
        self.record, self.sent = record, []

    def __getitem__(self, _name):
        return self

    def get(self, **_kwargs):
        return SimpleNamespace(json=lambda: {"metadata": self.record}, status_code=200)

    def post(self, **kwargs):
        self.sent.append(kwargs["json"])
        return SimpleNamespace(json=lambda: {"operation": "/1.0/operations/op-1"}, status_code=202)


def _client(profiles):
    return SimpleNamespace(api=SimpleNamespace(instances=_Instances({**SOURCE, "profiles": profiles})))


# Incus answers null for an instance without a profile, LXD an empty list. `default` would add its
# own disk and network card to the copy.
@pytest.mark.parametrize(("source", "sent"), [(None, []), ([], []), (["web"], ["web"])])
def test_a_move_to_another_cluster_sends_the_profiles_of_the_source(source, sent) -> None:
    client = _client(source)
    mobility.accept_migration_on_target(
        client, target_name="app-02", target_project="cust-b", source_operation_url="https://192.0.2.10/op",
        source_certificate="cert", secrets={},
        definition=mobility.read_instance_definition(client, "app-01", "cust-a"),
    )
    assert client.api.instances.sent[-1]["profiles"] == sent


@pytest.mark.parametrize(("source", "sent"), [(None, []), ([], []), (["web"], ["web"])])
def test_a_copy_on_the_same_cluster_sends_the_profiles_of_the_source(source, sent) -> None:
    client = _client(source)
    mobility.copy_within_cluster(
        client, source_name="app-01", source_project="cust-a", target_name="app-02", target_project="cust-a",
    )
    assert client.api.instances.sent[-1]["profiles"] == sent
