"""The first patched daemon build per feature, per engine, per release line.

Some features are safe only on a daemon carrying a particular fix. This one table, pure stdlib so
core and services can both import it, judges an engine the same way for every feature.

A floor is a feature-track minimum plus per-line minimums for maintained lines (LXD and Incus
LTS). A version on a listed line must reach that line's minimum; any other version must reach the
track minimum, which refuses a feature release that never got the backport. Each Incus LTS
minimum is the first tag on that branch containing the backport, read from github.com/lxc/incus
(tests/test_every_feature_floor_reads_one_table.py lists the commits); it cannot be derived from
the track minimum. Revisit when a new advisory batch lands.

A line mapped to None has no released build with the fix yet: every version on it is refused and
the track minimum is named as the way forward. A line in `residual_lines` passes, but its newest
fixes still leave advisories that only the feature track carries, so the verdict carries a notice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence

Version = tuple[int, int, int]

_VERSION = re.compile(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?")
_ENGINE_LABELS = {"lxd": "LXD", "incus": "Incus"}


@dataclass(frozen=True)
class Floor:
    track: Version
    lines: Mapping[tuple[int, int], Optional[Version]] = field(default_factory=dict)
    # Majors above this are refused until someone reviews them; None admits any newer major.
    newest_major: Optional[int] = None
    # Lines whose newest fix still leaves advisories only the track carries (see the docstring).
    residual_lines: frozenset[tuple[int, int]] = frozenset()
    residual_advisories: str = ""

    def minimum_for(self, version: Version) -> Version:
        line = version[:2]
        if line in self.lines:
            return self.lines[line] or self.track
        return self.track

    def unpatched_line(self, version: Version) -> bool:
        return version[:2] in self.lines and self.lines[version[:2]] is None


# The LXD advisory batch on the file API helper, images, backups, migration secrets and
# restricted projects (GHSA-7w4q-6726-h2w5, GHSA-f886-r3x9-fp2r, GHSA-3p86-jgmm-hp96 and others),
# fixed in 4.0.16, 5.0.12, 5.21.10 and 6.10.2. It also covers the 5.21.9 certificate-chain fix.
_LXD_NOVEMBER_2026 = Floor(track=(6, 10, 2), lines={(4, 0): (4, 0, 16), (5, 0): (5, 0, 12), (5, 21): (5, 21, 10)})
# What a restricted certificate meets: the batch plus GHSA-jgqp-w77q-4m87 and GHSA-86fg-v73j-r37j
# (5.0.13, 5.21.11, 6.10.3). GHSA-m976-4gjw-7vhp and GHSA-xcgc-pm37-9frm are fixed only on 6.10.
_LXD_RESTRICTED_CLIENTS = Floor(
    track=(6, 10, 3),
    lines={(4, 0): (4, 0, 16), (5, 0): (5, 0, 13), (5, 21): (5, 21, 11)},
    residual_lines=frozenset({(4, 0), (5, 0), (5, 21)}),
    residual_advisories="GHSA-m976-4gjw-7vhp, GHSA-xcgc-pm37-9frm",
)
# The matching Incus batch, fixed in 7.7.0. No LTS tag past v6.0.7 and v7.0.2 carries it yet; list the
# first one that does here once it is verified.
_INCUS_NOVEMBER_2026 = Floor(track=(7, 7, 0), lines={(6, 0): None, (7, 0): None})

# feature -> engine -> floor. An engine missing from a feature has no floor wired for it.
FLOORS: dict[str, dict[str, Floor]] = {
    # Files read through the daemon's file API helper, which instance-controlled files and container
    # root could steer onto the host (LXD GHSA-7w4q-6726-h2w5, Incus GHSA-28m6-7v43-rr8m).
    "instance_files": {"lxd": _LXD_NOVEMBER_2026, "incus": _INCUS_NOVEMBER_2026},
    # Migration secrets leaked to event and operation viewers, and push-mode receive paths that trusted
    # the peer (LXD GHSA-3p86-jgmm-hp96, GHSA-w75w-3wf7-g5pg, GHSA-hfwr-h8hx-pw2g; Incus GHSA-j5qp-xv8h-whfp).
    "migration": {
        "lxd": Floor(track=(6, 10, 2), lines={(5, 0): (5, 0, 12), (5, 21): (5, 21, 10)}, newest_major=6),
        "incus": Floor(track=_INCUS_NOVEMBER_2026.track, lines=_INCUS_NOVEMBER_2026.lines, newest_major=7),
    },
    # Restricted certificates: a key must be held to its project.
    "client_keys": {"lxd": _LXD_RESTRICTED_CLIENTS, "incus": _INCUS_NOVEMBER_2026},
    # What the release card calls a security update.
    "security_baseline": {"lxd": _LXD_RESTRICTED_CLIENTS, "incus": _INCUS_NOVEMBER_2026},
    # An image import unpacks the image's metadata area as root on the host (LXD GHSA-f886-r3x9-fp2r,
    # GHSA-f5f6-6x9q-gh3f, GHSA-cqmv-vjc9-5h35; Incus GHSA-mmh3-jfjc-6vc2).
    "image_import": {"lxd": _LXD_NOVEMBER_2026, "incus": _INCUS_NOVEMBER_2026},
}


@dataclass(frozen=True)
class FloorVerdict:
    allowed: bool
    code: str  # ok | no_floor | below_floor | newer_series | unknown_version
    reason: str
    seen: Optional[str] = None
    minimum: Optional[str] = None
    engine: Optional[str] = None  # display label, ex; "Incus"
    # Set on an allowed verdict whose line still lacks fixes only the feature track carries.
    notice: Optional[str] = None


def parse_version(value: object) -> Optional[Version]:
    match = _VERSION.match(str(value or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def _dotted(version: Version) -> str:
    return ".".join(str(part) for part in version)


def _oldest(version: str, member_versions: Sequence[str]) -> tuple[str, Optional[Version]]:
    """The version a cluster is judged by: its oldest member's, when members are known."""
    candidates = [(parse_version(v), str(v)) for v in (member_versions or ()) if v]
    if not candidates:
        return version, parse_version(version)
    if any(parsed is None for parsed, _raw in candidates):
        unreadable = next(raw for parsed, raw in candidates if parsed is None)
        return unreadable, None
    parsed, raw = min(candidates)
    return raw, parsed


def floor_verdict(
    feature: str,
    engine: Optional[str],
    version: Optional[str],
    *,
    member_versions: Sequence[str] = (),
) -> FloorVerdict:
    """Whether `engine` at `version` carries the fix `feature` depends on.

    Raises KeyError for a feature the table does not know, since that is a typo in the caller.
    """
    floors = FLOORS[feature]
    key = (engine or "").strip().lower()
    label = _ENGINE_LABELS.get(key, engine or "This hypervisor")
    floor = floors.get(key)
    if floor is None:
        return FloorVerdict(True, "no_floor", f"No {feature} floor applies to {label}.", engine=label)
    raw, parsed = _oldest(str(version or "").strip(), member_versions)
    if parsed is None:
        return FloorVerdict(
            False, "unknown_version", f"{label} did not report a readable version.", seen=raw or None, engine=label
        )
    minimum = _dotted(floor.minimum_for(parsed))
    if floor.newest_major is not None and parsed[0] > floor.newest_major:
        return FloorVerdict(
            False,
            "newer_series",
            f"{label} {raw} belongs to a release series not reviewed yet.",
            seen=raw,
            minimum=minimum,
            engine=label,
        )
    if floor.unpatched_line(parsed):
        line = f"{parsed[0]}.{parsed[1]}"
        return FloorVerdict(
            False,
            "below_floor",
            f"No released {label} {line} build carries the fix this needs yet; {minimum} does.",
            seen=raw,
            minimum=minimum,
            engine=label,
        )
    if parsed < floor.minimum_for(parsed):
        return FloorVerdict(
            False,
            "below_floor",
            f"{label} {raw} predates {minimum}, the first build of its line with the fix this needs.",
            seen=raw,
            minimum=minimum,
            engine=label,
        )
    notice = None
    if parsed[:2] in floor.residual_lines:
        track = _dotted(floor.track)
        notice = (
            f"{label} {parsed[0]}.{parsed[1]} has every fix its line has received, but "
            f"{floor.residual_advisories} are fixed only in {track}. Moving to {track} or newer is recommended."
        )
    return FloorVerdict(
        True, "ok", f"{label} {raw} carries the fix.", seen=raw, minimum=minimum, engine=label, notice=notice
    )


__all__ = ["FLOORS", "Floor", "FloorVerdict", "floor_verdict", "parse_version"]
