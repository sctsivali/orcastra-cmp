"""The latest LXD and Incus advisory batches raise every feature floor.

Evidence, from the GitHub security advisories of canonical/lxd and lxc/incus:

- LXD: the restricted-project, file API helper, image, backup and migration fixes are in 4.0.16,
  5.0.12, 5.21.10 and 6.10.2 (for example GHSA-7w4q-6726-h2w5, GHSA-f886-r3x9-fp2r,
  GHSA-3p86-jgmm-hp96, GHSA-q3xj-r9qq-p638). GHSA-jgqp-w77q-4m87 and GHSA-86fg-v73j-r37j follow in
  5.0.13, 5.21.11 and 6.10.3. GHSA-m976-4gjw-7vhp and GHSA-xcgc-pm37-9frm are fixed only in the
  6.10 feature track, so the LTS lines keep a residual notice for keys.
- Incus: the batch is fixed in 7.7.0. Neither LTS line has a tagged build with it yet (newest
  v6.0.7 and v7.0.2), so no LTS build passes until one is verified and listed.
"""

import pytest

from app.core.engine_baseline import floor_verdict


@pytest.mark.parametrize(
    "version,allowed,minimum",
    [
        ("5.21.9", False, "5.21.10"),
        ("5.21.10", True, "5.21.10"),
        ("6.10.1", False, "6.10.2"),
        ("6.10.2", True, "6.10.2"),
        ("5.0.11", False, "5.0.12"),
        ("5.0.12", True, "5.0.12"),
        ("4.0.15", False, "4.0.16"),
        ("5.20", False, "6.10.2"),
    ],
)
@pytest.mark.parametrize("feature", ["instance_files", "image_import"])
def test_lxd_file_and_image_features_need_the_november_builds(feature, version, allowed, minimum):
    verdict = floor_verdict(feature, "lxd", version)
    assert (verdict.allowed, verdict.minimum) == (allowed, minimum)


@pytest.mark.parametrize(
    "version,allowed,minimum",
    [("5.21.9", False, "5.21.10"), ("5.21.10", True, "5.21.10"), ("6.10.1", False, "6.10.2"), ("5.0.12", True, "5.0.12")],
)
def test_lxd_migration_needs_the_builds_that_stop_leaking_migration_secrets(version, allowed, minimum):
    verdict = floor_verdict("migration", "lxd", version)
    assert (verdict.allowed, verdict.minimum) == (allowed, minimum)


@pytest.mark.parametrize(
    "version,allowed,minimum,residual",
    [
        ("5.21.8", False, "5.21.11", False),
        ("5.21.10", False, "5.21.11", False),
        ("5.21.11", True, "5.21.11", True),
        ("5.0.12", False, "5.0.13", False),
        ("5.0.13", True, "5.0.13", True),
        ("4.0.16", True, "4.0.16", True),
        ("6.10.2", False, "6.10.3", False),
        ("6.10.3", True, "6.10.3", False),
        ("6.11.0", True, "6.10.3", False),
    ],
)
@pytest.mark.parametrize("feature", ["client_keys", "security_baseline"])
def test_lxd_keys_and_the_security_flag_follow_the_newest_fixes(feature, version, allowed, minimum, residual):
    verdict = floor_verdict(feature, "lxd", version)
    assert (verdict.allowed, verdict.minimum) == (allowed, minimum)
    if residual:
        assert verdict.notice and "6.10.3" in verdict.notice
    else:
        assert verdict.notice is None


@pytest.mark.parametrize("feature", ["instance_files", "image_import", "migration", "client_keys", "security_baseline"])
@pytest.mark.parametrize(
    "version,allowed",
    [("7.7.0", True), ("7.7", True), ("7.6.0", False), ("7.0.2", False), ("6.0.7", False), ("6.0.8", False), ("7.0.3", False)],
)
def test_incus_needs_7_7_until_an_lts_build_carries_the_batch(feature, version, allowed):
    verdict = floor_verdict(feature, "incus", version)
    assert verdict.allowed is allowed
    if not allowed:
        assert verdict.minimum == "7.7.0"


def test_an_lts_line_without_a_patched_build_says_so():
    verdict = floor_verdict("client_keys", "incus", "6.0.7")
    assert verdict.code == "below_floor"
    assert "6.0" in verdict.reason and "7.7.0" in verdict.reason


def test_an_engine_missing_from_the_table_has_no_floor():
    verdict = floor_verdict("client_keys", "someengine", "1.0")
    assert (verdict.allowed, verdict.code) == (True, "no_floor")
