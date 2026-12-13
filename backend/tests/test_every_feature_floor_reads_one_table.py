"""Every feature whose safety depends on a daemon fix reads its minimum build from one table.

The per-line numbers for the November 2026 batches live in
tests/test_the_november_2026_daemon_advisories_raise_every_floor.py with their evidence. This file
holds the behaviour every floor shares: the oldest member decides, an unreadable version is refused,
an unknown feature is a programming error, and the reason names the engine and the build to reach.
"""

import pytest

from app.core.engine_baseline import floor_verdict, parse_version


def test_the_oldest_member_decides_a_mixed_cluster():
    verdict = floor_verdict("security_baseline", "incus", "7.7", member_versions=["7.7", "7.6.0", "7.7"])
    assert verdict.allowed is False
    assert verdict.seen == "7.6.0"


def test_an_unreadable_version_is_refused_not_guessed():
    verdict = floor_verdict("security_baseline", "incus", "not-a-version")
    assert verdict.allowed is False
    assert verdict.code == "unknown_version"


def test_a_feature_without_a_floor_for_the_engine_says_so():
    """An engine the table does not list is not judged; the caller must not read that as a refusal."""
    verdict = floor_verdict("client_keys", "not-a-listed-engine", "5.21.8")
    assert verdict.allowed is True
    assert verdict.code == "no_floor"


def test_an_unknown_feature_is_a_programming_error():
    with pytest.raises(KeyError):
        floor_verdict("no_such_feature", "incus", "7.6")


@pytest.mark.parametrize("raw,parsed", [("7.6", (7, 6, 0)), ("5.21.8", (5, 21, 8)), ("6.0.7-1", (6, 0, 7)), ("x", None)])
def test_versions_parse_like_the_daemons_print_them(raw, parsed):
    assert parse_version(raw) == parsed


def test_the_reason_names_the_engine_and_the_minimum():
    verdict = floor_verdict("security_baseline", "lxd", "5.21.9")
    assert "LXD 5.21.9" in verdict.reason
    assert "5.21.11" in verdict.reason
