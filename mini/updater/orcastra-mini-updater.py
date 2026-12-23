#!/usr/bin/env python3
"""Orcastra Mini host updater: applies an update Orcastra Flow signed, with a backup and a rollback.

The orca-flow-agent container drops each update request Flow sends into config/flow/updates as
<name>.json plus <name>.json.sig (a raw Ed25519 signature over the JSON's exact bytes). systemd's
orcastra-mini-updater.path starts this script when the folder changes. Only this script, on the
host, touches Docker: no container holds docker.sock for updates.

A request is applied only when every check passes:
  * the signature verifies against config/flow/update-signing.pub (Flow's key, kept at connect)
  * kind is "mini-update" and instance_id is this Mini's (config/flow/connection.json)
  * it has not expired (expires_at, at most MAX_WINDOW after issued_at) and its nonce is new
  * version is a release number newer than the running APP_VERSION (never a downgrade)

Then: pg_dump to BACKUP_DIR, APP_VERSION in the env files, pull, `up -d backend frontend`, wait
for the backend to be healthy; if it is not, the previous APP_VERSION comes back the same way.
The outcome goes to config/flow/update-status.json, which the agent reports to Flow.

Python 3.8+ standard library and openssl only. Run as root by the systemd unit.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, Optional, Tuple

KIND = "mini-update"
MAX_WINDOW = 24 * 3600
VERSION = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-([A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*))?$")
NAME = re.compile(r"^[A-Za-z0-9_-]{1,80}\.json$")


class Refused(Exception):
    pass


# -- checks -------------------------------------------------------------------------------------

def version_key(version: str) -> Tuple:
    match = VERSION.match(version or "")
    if not match:
        raise Refused(f"not a release number: {version!r}")
    major, minor, patch, pre = match.groups()
    # A release sorts after its pre-releases (1.0.0-rc.2 < 1.0.0).
    return (int(major), int(minor), int(patch), 1 if pre is None else 0, pre or "")


def verify_signature(payload_path: str, signature_path: str, public_key: str) -> bool:
    if not os.path.exists(public_key):
        return False
    result = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", public_key, "-rawin",
                             "-in", payload_path, "-sigfile", signature_path],
                            capture_output=True, text=True, timeout=30)
    return result.returncode == 0 and "Signature Verified Successfully" in result.stdout


def check_request(request: Dict, *, instance_id: str, current_version: str, seen: Dict[str, int],
                  now: Optional[float] = None) -> str:
    """The version to install, or Refused with the reason."""
    now = time.time() if now is None else now
    if request.get("kind") != KIND:
        raise Refused("not a Mini update request")
    if not instance_id or request.get("instance_id") != instance_id:
        raise Refused("for another instance")
    try:
        issued, expires = int(request["issued_at"]), int(request["expires_at"])
    except (KeyError, TypeError, ValueError):
        raise Refused("no validity window")
    if not issued - 300 <= now <= expires or expires - issued > MAX_WINDOW:
        raise Refused("expired or not yet valid")
    nonce = str(request.get("nonce") or "")
    if not re.match(r"^[A-Za-z0-9_-]{16,128}$", nonce):
        raise Refused("no nonce")
    if nonce in seen:
        raise Refused("already used")
    version = str(request.get("version") or "")
    if version_key(version) <= version_key(current_version):
        raise Refused(f"{version} is not newer than {current_version}")
    return version


# -- the deployment -----------------------------------------------------------------------------

def read_env(path: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def set_env(path: str, key: str, value: str) -> None:
    if not os.path.exists(path):
        return
    text = open(path, encoding="utf-8").read()
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.M)
    text = pattern.sub(f"{key}={value}", text) if pattern.search(text) else text.rstrip("\n") + f"\n{key}={value}\n"
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".updater.")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_json(path: str, data: Dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".updater.")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


class Deployment:
    def __init__(self, directory: str, env_file: str, project: str, backup_dir: str) -> None:
        self.dir = directory
        self.env_file = os.path.join(directory, env_file)
        self.project = project
        self.backup_dir = backup_dir
        self.flow = os.path.join(directory, "config", "flow")

    def compose(self, *args: str, timeout: int = 900, stdout=None) -> subprocess.CompletedProcess:
        argv = ["docker", "compose", "-p", self.project, "-f", os.path.join(self.dir, "docker-compose.mini.yml"),
                "--env-file", self.env_file] + list(args)
        return subprocess.run(argv, cwd=self.dir, timeout=timeout, stdout=stdout or subprocess.PIPE,
                              stderr=subprocess.PIPE, check=False)

    def version(self) -> str:
        return read_env(self.env_file).get("APP_VERSION", "")

    def set_version(self, version: str) -> None:
        for path in {self.env_file, os.path.join(self.dir, ".env")}:
            set_env(path, "APP_VERSION", version)

    def backup(self, version: str) -> str:
        env = read_env(self.env_file)
        os.makedirs(self.backup_dir, mode=0o700, exist_ok=True)
        stamp = _dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        target = os.path.join(self.backup_dir, f"orcastra-mini-{stamp}-{version}.sql.gz")
        with tempfile.TemporaryFile() as raw:
            result = self.compose("exec", "-T", "postgres", "pg_dump", "-U", env.get("POSTGRES_USER", "orcastra"),
                                  "-d", env.get("POSTGRES_DB", "orcastra"), "--no-owner", stdout=raw)
            if result.returncode != 0:
                raise Refused("the database backup failed; nothing was changed")
            raw.seek(0)
            with gzip.open(target, "wb") as out:
                shutil.copyfileobj(raw, out)
        os.chmod(target, 0o600)
        return target

    def roll_to(self, version: str) -> bool:
        self.set_version(version)
        if self.compose("pull", "backend", "frontend").returncode != 0:
            return False
        if self.compose("up", "-d", "backend", "frontend").returncode != 0:
            return False
        return self.wait_healthy()

    def wait_healthy(self, seconds: int = 300) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline:
            result = self.compose("ps", "--format", "json", "backend", timeout=60)
            rows = [json.loads(l) for l in result.stdout.decode().splitlines() if l.startswith("{")]
            if rows and all(r.get("Health") == "healthy" for r in rows):
                return True
            time.sleep(5)
        return False


# -- one pass over the spool --------------------------------------------------------------------

def process(dep: Deployment, state_dir: str, *, dry_run: bool = False) -> int:
    spool = os.path.join(dep.flow, "updates")
    connection = {}
    try:
        connection = json.load(open(os.path.join(dep.flow, "connection.json"), encoding="utf-8"))
    except (OSError, ValueError):
        pass
    seen_path = os.path.join(state_dir, "seen-nonces.json")
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    try:
        seen = json.load(open(seen_path, encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    now = int(time.time())
    seen = {n: t for n, t in seen.items() if now - int(t) < 7 * 86400}
    handled = 0
    for name in sorted(os.listdir(spool)) if os.path.isdir(spool) else []:
        if not NAME.match(name):
            continue
        payload, signature = os.path.join(spool, name), os.path.join(spool, name + ".sig")
        status = {"request": name, "at": now}
        try:
            if not os.path.exists(signature) or not verify_signature(payload, signature,
                                                                     os.path.join(dep.flow, "update-signing.pub")):
                raise Refused("the signature does not verify")
            request = json.load(open(payload, encoding="utf-8"))
            current = dep.version()
            version = check_request(request, instance_id=str(connection.get("instance_id") or ""),
                                    current_version=current, seen=seen)
            seen[request["nonce"]] = now
            write_json(seen_path, seen)
            status.update({"from": current, "to": version})
            if dry_run:
                status["result"] = "would_apply"
            else:
                status["backup"] = dep.backup(current)
                if dep.roll_to(version):
                    status["result"] = "applied"
                else:
                    status["result"] = "rolled_back" if dep.roll_to(current) else "rollback_failed"
        except Refused as exc:
            status.update({"result": "refused", "reason": str(exc)})
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            status.update({"result": "error", "reason": type(exc).__name__})
        for path in (payload, signature):
            if os.path.exists(path):
                os.unlink(path)
        write_json(os.path.join(dep.flow, "update-status.json"), status)
        print(json.dumps(status), flush=True)
        handled += 1
    return handled


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Apply Orcastra Flow's signed Mini updates")
    parser.add_argument("--dir", required=True, help="the Mini deployment directory")
    parser.add_argument("--env-file", default=".env.mini")
    parser.add_argument("--project", default="orcastra-mini")
    parser.add_argument("--backup-dir", default="/var/backups/orcastra-mini")
    parser.add_argument("--state-dir", default="/var/lib/orcastra-mini-updater")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    dep = Deployment(args.dir, args.env_file, args.project, args.backup_dir)
    process(dep, args.state_dir, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
