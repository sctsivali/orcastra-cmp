"""What the snap build fetches from outside: held to numbers kept in this repository."""

import re

import pytest

from tests._snap_scripts import REPO


def test_what_the_build_downloads_is_checked_against_a_number_kept_here() -> None:
    recipe = (REPO / "snap" / "snapcraft.yaml").read_text()
    parts = [part for part in re.split(r"\n  (?=[\w-]+:\n    plugin)", recipe) if "releases/download" in part or "nodejs.org/dist" in part]
    assert len(parts) == 2
    for part in parts:
        assert len(set(re.findall(r"\b[0-9a-f]{64}\b", part))) == 2 and part.count("sha256sum -c") == 1
        assert "|| true" not in part
        assert not re.search(r"curl .*sums", part, re.I), "a list from the same server proves nothing about the file"


@pytest.mark.parametrize("workflow", ["snap.yml", "snap-publish.yml"])
def test_every_action_is_a_commit(workflow: str) -> None:
    text = (REPO / ".github" / "workflows" / workflow).read_text()
    for used in re.findall(r"uses: *(\S+)", text):
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", used), used
