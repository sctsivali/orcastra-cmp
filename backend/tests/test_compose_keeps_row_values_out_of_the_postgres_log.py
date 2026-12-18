"""The Postgres server log names the error, never the row that caused it.

At the default verbosity Postgres writes DETAIL lines such as `Key (email)=(...) already exists`
and `Failing row contains (...)` to its log, and every container's log is shipped to OpenSearch.
Terse keeps the error, the constraint and the statement (its values are $n placeholders) and drops
DETAIL, HINT, QUERY and CONTEXT.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _settings(command: object) -> dict[str, str]:
    """`-c name=value` pairs of a postgres command, in either list or string form."""
    parts = command.split() if isinstance(command, str) else [str(part) for part in command or []]
    found: dict[str, str] = {}
    for flag, value in zip(parts, parts[1:]):
        if flag == "-c" and "=" in value:
            name, _, setting = value.partition("=")
            found[name.strip()] = setting.strip()
    return found


@pytest.mark.parametrize("compose", ["docker-compose.yml", "docker-compose.prod.yml"])
def test_postgres_logs_errors_tersely(compose: str) -> None:
    service = yaml.safe_load((ROOT / compose).read_text())["services"]["postgres"]
    command = service.get("command")
    assert command, f"{compose}: postgres runs at the default error verbosity"
    parts = command.split() if isinstance(command, str) else command
    # The image's entrypoint initialises the data directory only when it is handed `postgres`.
    assert parts[0] == "postgres"
    assert _settings(command).get("log_error_verbosity") == "terse"
