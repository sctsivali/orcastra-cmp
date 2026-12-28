"""Fluent Bit verifies OpenSearch with a CA file, so the release compose has to mount it."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_the_release_compose_mounts_the_logging_ca() -> None:
    services = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())["services"]
    assert (
        "./config/fluent-bit/orcastra-logging-ca.pem:/fluent-bit/etc/orcastra-logging-ca.pem:ro"
        in services["fluent-bit"]["volumes"]
    )
