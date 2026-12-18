"""Mini's Postgres logs an error without the row that caused it, as CMP's does.

The Mini compose is its own file, and the quick-start guide and the installer copy it; at the
default verbosity Postgres repeats the failing key or row (operator emails, addresses) in DETAIL.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_mini_postgres_logs_errors_tersely() -> None:
    service = yaml.safe_load((ROOT / "docker-compose.mini.yml").read_text())["services"]["postgres"]
    command = service.get("command")
    assert command and command[0] == "postgres"
    pairs = dict(zip(command[1::2], command[2::2]))
    assert pairs.get("-c") == "log_error_verbosity=terse"
