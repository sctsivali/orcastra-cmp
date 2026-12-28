"""No config key, device property or liblxc-bound value reaches a daemon with a line break in it.

LXD GHSA-h48h-p7xx-x84p (environment.* key names) and Incus GHSA-58vc-fxv9-grp7 (line breaks in
instance configuration) turn a newline into extra liblxc directives run as root on the host. The
daemons fixed it in their November 2026 builds; a cluster on an older build must not be reachable
through the dashboard, an API key or an MCP tool. Values that are documents by design (cloud-init,
user.*, image.* metadata and the raw.* keys only an owner may set) keep their line breaks.
"""

import pytest
from fastapi import HTTPException

from app.core.api_key_body import assert_canonical_proxy_params, canonical_raw_proxy_body
from app.core.lxd_config_text import body_text_problem, config_text_problem
from app.services.instance_security_policy import (
    ClusterOwnership,
    ClusterWritePolicy,
    InstanceSecurityPolicyViolation,
    validate_instance_payload,
)


@pytest.mark.parametrize(
    "config",
    [
        {"environment.FOO\nlxc.hook.pre-start": "x"},
        {"environment.FOO": "1\nlxc.hook.pre-start = /bin/sh -c id"},
        {"limits.cpu": "2\r\nlxc.apparmor.profile=unconfined"},
        {"linux.sysctl.net.ipv4.ip_forward": "1\n"},
        {"security.nesting": "true\x00"},
        {"security.syscalls.deny": "mount\x00"},
        {"security.syscalls.deny_default": "true\nlxc.apparmor.profile=unconfined"},
        {"security.syscalls.intercept.mount": "true\nlxc.cap.drop="},
        {"limits.memory\t": "1GiB"},
        {"": "x"},
        {"user.note": "ok\x1b[31m"},
    ],
)
def test_a_line_break_or_control_character_outside_a_document_key_is_named(config):
    assert config_text_problem(config) is not None


@pytest.mark.parametrize(
    "config",
    [
        {"cloud-init.user-data": "#cloud-config\npackages:\n  - curl\r\n"},
        {"user.user-data": "#cloud-config\nruncmd: []\n"},
        {"user.description": "line one\nline two\ttabbed"},
        {"image.description": "Ubuntu noble\n"},
        {"raw.lxc": "lxc.mount.auto = proc:rw\nlxc.cap.drop ="},
        {"security.syscalls.deny": "keyctl errno 38\nmount\n"},
        {"security.syscalls.allow": "read\nwrite\nexit_group"},
        {"limits.cpu": "2", "limits.memory": "2GiB", "environment.TZ": "Asia/Jakarta"},
        {"limits.cpu": 2, "boot.autostart": True},
    ],
)
def test_ordinary_config_and_document_values_pass(config):
    assert config_text_problem(config) is None


def test_a_device_property_with_a_line_break_is_named_without_echoing_its_value():
    body = {"devices": {"eth0": {"type": "nic", "network": "lxdbr0", "name": "eth0\nlxc.net.0.link=br0"}}}
    problem = body_text_problem(body)
    assert problem is not None and "eth0" in problem and "lxc.net" not in problem


def test_a_device_name_with_a_control_character_is_named():
    assert body_text_problem({"devices": {"root\n": {"type": "disk", "path": "/", "pool": "default"}}}) is not None


def test_a_nested_source_config_is_read_too():
    assert body_text_problem({"source": {"type": "copy", "config": {"environment.X": "a\nb"}}}) is not None


def test_the_raw_proxy_refuses_it_with_400():
    with pytest.raises(HTTPException) as caught:
        canonical_raw_proxy_body("PATCH", {"config": {"environment.A": "1\nlxc.hook.mount=/x"}})
    assert caught.value.status_code == 400
    assert "lxc.hook" not in str(caught.value.detail)


def test_a_proxy_operation_refuses_it_with_400():
    with pytest.raises(HTTPException) as caught:
        assert_canonical_proxy_params("update_instance", {"name": "c1", "config": {"limits.cpu": "1\n2"}})
    assert caught.value.status_code == 400


def test_a_get_through_the_raw_proxy_is_not_judged():
    assert canonical_raw_proxy_body("GET", {"config": {"x": "a\nb"}}) is None


def _policy(ownership: ClusterOwnership) -> ClusterWritePolicy:
    from app.core.rbac import Role

    return ClusterWritePolicy(cluster_id="c", role=Role.ADMIN, ownership=ownership)


@pytest.mark.parametrize("ownership", [ClusterOwnership.EXCLUSIVE, ClusterOwnership.SHARED])
def test_the_dashboard_refuses_it_for_every_owner(ownership):
    with pytest.raises(InstanceSecurityPolicyViolation) as caught:
        validate_instance_payload(_policy(ownership), config={"environment.A": "1\nlxc.x=y"}, devices={})
    assert caught.value.status_code == 422
    assert caught.value.code == "config_text_not_allowed"


def test_an_owner_keeps_raw_config_with_line_breaks():
    validate_instance_payload(
        _policy(ClusterOwnership.EXCLUSIVE), config={"raw.lxc": "lxc.a = 1\nlxc.b = 2"}, devices={}
    )
