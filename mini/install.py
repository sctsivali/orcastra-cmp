#!/usr/bin/env python3
"""Orcastra Mini from this tree in one command: environment, configuration, Vault, start.

    ./mini/install.sh --host mini.lan                       # everything, Vault keys shown once
    ./mini/install.sh --host 192.168.1.20 --auto-unseal     # Vault unseals itself after restarts
    ./mini/install.sh --host mini.lan --flow                # also start the Orcastra Flow agent
    python3 mini/install.py env --host mini.lan             # only write .env.mini (make mini-env)

Python 3.8+ standard library only. Safe to re-run: secrets already in the env file are kept, the
LAN certificate is kept, an initialised Vault is not initialised again. It never prints a secret
except the Vault keys at first initialisation without --auto-unseal (shown once, as Vault itself
does, for the operator to store offline).

The env file is written for both readers: the Makefile's --env-file (.env.mini by default) and the
compose file's `env_file: [.env]`, which gets the same content.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(ROOT, ".env.mini.example")
COMPOSE_FILE = os.path.join(ROOT, "docker-compose.mini.yml")
CA_COMMON_NAME = "Orcastra Mini CA"
CA_TTL = "87600h"
ROLE_MAX_TTL = "8760h"

# Secrets generated once and kept on every later run.
SECRETS = ("POSTGRES_PASSWORD", "SECRET_KEY", "LOCAL_JWT_SECRET", "NEXTAUTH_SECRET", "AUTH_PROXY_SECRET",
           "BOOTSTRAP_ADMIN_TOKEN")
_LINE = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=(.*)$")
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


class InstallError(Exception):
    pass


def say(message: str) -> None:
    print(f"==> {message}", flush=True)


# -- the env file -------------------------------------------------------------------------------

def parse_env(text: str) -> Dict[str, str]:
    """KEY=value pairs of the uncommented lines."""
    values: Dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def check_host(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if not _HOST.match(host):
        raise InstallError(f"--host {host!r} is neither an IP address nor a host name")
    return host


def render_env(template: str, existing: Dict[str, str], *, host: str, port: int,
               flow: bool = False, auto_unseal: bool = False,
               token=lambda: secrets.token_hex(32)) -> str:
    """The env file: the example's lines in order, filled. Existing values win, except URLs and
    COMPOSE_PROFILES, which follow --host/--port and the options of this run."""
    values = dict(existing)
    for key in SECRETS:
        if not values.get(key):
            values[key] = token()
    if values["LOCAL_JWT_SECRET"] == values.get("SECRET_KEY"):
        values["LOCAL_JWT_SECRET"] = token()
    user = values.get("POSTGRES_USER") or "orcastra"
    db = values.get("POSTGRES_DB") or "orcastra"
    values.setdefault("POSTGRES_USER", user)
    values.setdefault("POSTGRES_DB", db)
    values["DATABASE_URL"] = f"postgresql+asyncpg://{user}:{values['POSTGRES_PASSWORD']}@postgres:5432/{db}"
    authority = f"[{host}]" if ":" in host else host
    url = f"https://{authority}:{port}"
    values["HTTPS_PORT"] = str(port)
    values["NEXTAUTH_URL"] = url
    values["NEXT_PUBLIC_API_URL"] = url
    values["CORS_ORIGINS"] = url
    values["MINI_HOST"] = host
    profiles = [p for p in (values.get("COMPOSE_PROFILES") or "").split(",") if p and p not in ("flow", "auto-unseal")]
    if flow:
        profiles.append("flow")
    if auto_unseal:
        profiles.append("auto-unseal")
    values["COMPOSE_PROFILES"] = ",".join(profiles)
    values.setdefault("FLOW_URL", "https://flow.orcastra.io")
    values.setdefault("FLOW_GATEWAY_DOMAIN", "flow.orcastra.io")

    out: List[str] = []
    seen = set()
    for line in template.splitlines():
        match = _LINE.match(line)
        commented = line.lstrip().startswith("#")
        if match and (not commented or match.group(1) in existing):
            key = match.group(1)
            if key in seen:
                continue
            seen.add(key)
            out.append(f"{key}={values.get(key, match.group(2))}")
        else:
            out.append(line)
    extra = [k for k in values if k not in seen]
    if extra:
        out.append("")
        out.append("# Written by mini/install.py")
        out.extend(f"{k}={values[k]}" for k in extra)
    return "\n".join(out).rstrip("\n") + "\n"


def write_private(path: str, body: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".install.", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def set_env_value(path: str, key: str, value: str) -> None:
    text = open(path, encoding="utf-8").read()
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.M)
    text = pattern.sub(f"{key}={value}", text) if pattern.search(text) else text.rstrip("\n") + f"\n{key}={value}\n"
    write_private(path, text)


def _shown(path: str) -> str:
    rel = os.path.relpath(path, ROOT)
    return path if rel.startswith("..") else rel


def write_env(env_file: str, *, host: str, port: int, flow: bool, auto_unseal: bool,
              compose_copy: bool = True) -> None:
    template = open(EXAMPLE, encoding="utf-8").read()
    existing = parse_env(open(env_file, encoding="utf-8").read()) if os.path.exists(env_file) else {}
    body = render_env(template, existing, host=host, port=port, flow=flow, auto_unseal=auto_unseal)
    write_private(env_file, body)
    compose_env = os.path.join(ROOT, ".env")
    if compose_copy and os.path.abspath(env_file) != compose_env:
        write_private(compose_env, body)
    say(f"{_shown(env_file)} written (secrets kept or generated, mode 600)")


# -- configuration, certificate ------------------------------------------------------------------

def prepare_config(host: str) -> None:
    for sub in ("nginx/certs", "vault", "backend", "flow/updates"):
        os.makedirs(os.path.join(ROOT, "config", sub), exist_ok=True)
    os.chmod(os.path.join(ROOT, "config", "flow"), 0o770)
    copies = (("mini/nginx/mini.conf", "config/nginx/mini.conf"), ("mini/vault/vault.hcl", "config/vault/vault.hcl"),
              ("mini/vault/unseal.sh", "config/vault/unseal.sh"))
    for source, target in copies:
        shutil.copyfile(os.path.join(ROOT, source), os.path.join(ROOT, target))
    crt = os.path.join(ROOT, "config/nginx/certs/server.crt")
    key = os.path.join(ROOT, "config/nginx/certs/server.key")
    if os.path.exists(crt) and os.path.exists(key):
        say("LAN certificate kept (config/nginx/certs/server.crt)")
        return
    try:
        ipaddress.ip_address(host)
        san = f"IP:{host}"
    except ValueError:
        san = f"DNS:{host}"
    run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825", "-keyout", key, "-out", crt,
         "-subj", f"/CN={host}", "-addext", f"subjectAltName={san}"], quiet=True)
    os.chmod(key, 0o600)
    say(f"self-signed LAN certificate written for {san}")


# -- processes ----------------------------------------------------------------------------------

def run(argv: Sequence[str], *, quiet: bool = False, check: bool = True, stdin: Optional[str] = None,
        timeout: int = 600) -> subprocess.CompletedProcess:
    result = subprocess.run(list(argv), cwd=ROOT, input=stdin, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-5:]
        raise InstallError(f"{argv[0]} {argv[1] if len(argv) > 1 else ''} failed: " + " | ".join(tail))
    if not quiet and result.stdout.strip():
        print(result.stdout.rstrip())
    return result


class Compose:
    def __init__(self, project: str, env_file: str) -> None:
        self.base = ["docker", "compose", "-p", project, "-f", COMPOSE_FILE, "--env-file", env_file]

    def __call__(self, *args: str, **kw) -> subprocess.CompletedProcess:
        return run(self.base + list(args), **kw)

    def vault(self, args: Sequence[str], *, token: str = "", check: bool = True,
              stdin: Optional[str] = None) -> subprocess.CompletedProcess:
        env = ["-e", "VAULT_ADDR=http://127.0.0.1:8200"]
        environ = None
        if token:
            # Passed by name: the value rides in the environment, which `ps` on the host does not show.
            env += ["-e", "VAULT_TOKEN"]
            environ = dict(os.environ, VAULT_TOKEN=token)
        argv = self.base + ["exec", "-T"] + env + ["vault", "vault"] + list(args)
        result = subprocess.run(argv, cwd=ROOT, input=stdin, text=True, capture_output=True, timeout=120, env=environ)
        if check and result.returncode != 0:
            # Vault's own message only: no argument here carries a secret, but stay terse anyway.
            raise InstallError(f"vault {' '.join(args[:2])} failed")
        return result


def preflight() -> None:
    for tool in ("docker", "openssl"):
        if not shutil.which(tool):
            raise InstallError(f"{tool} is not installed")
    if run(["docker", "compose", "version"], quiet=True, check=False).returncode != 0:
        raise InstallError("docker compose (v2) is not available")


# -- Vault --------------------------------------------------------------------------------------

def vault_status(compose: Compose) -> Optional[dict]:
    result = compose.vault(["status", "-format=json"], check=False)
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def setup_vault(compose: Compose, env_file: str, *, auto_unseal: bool, shares: int, threshold: int) -> None:
    status = None
    for _ in range(30):
        status = vault_status(compose)
        if status is not None:
            break
        time.sleep(2)
    if status is None:
        raise InstallError("Vault does not answer; see: docker compose logs vault")
    keys_file = os.path.join(ROOT, "config/vault/unseal-keys")
    root = parse_env(open(env_file, encoding="utf-8").read()).get("VAULT_TOKEN", "")
    keys: List[str] = []
    if not status.get("initialized"):
        init = json.loads(compose.vault(["operator", "init", f"-key-shares={shares}",
                                         f"-key-threshold={threshold}", "-format=json"]).stdout)
        keys, root = init["unseal_keys_b64"], init["root_token"]
        if auto_unseal:
            write_private(keys_file, "\n".join(keys[:threshold]) + "\n")
            say("Vault initialised; key shares written to config/vault/unseal-keys (mode 600) for auto-unseal")
        else:
            print("\n" + "=" * 72 + "\n SAVE THESE NOW: shown once, written nowhere\n" + "=" * 72)
            for index, share in enumerate(keys, 1):
                print(f"  Unseal key {index}: {share}")
            print(f"  (Any {threshold} of them unseal Vault after a restart, from Host Health.)\n" + "=" * 72 + "\n")
        set_env_value(env_file, "VAULT_TOKEN", root)
        if os.path.abspath(env_file) != os.path.join(ROOT, ".env"):
            set_env_value(os.path.join(ROOT, ".env"), "VAULT_TOKEN", root)
    if (vault_status(compose) or {}).get("sealed", True):
        if not keys and os.path.exists(keys_file):
            keys = [k.strip() for k in open(keys_file, encoding="utf-8") if k.strip() and not k.startswith("#")]
        if not keys:
            raise InstallError("Vault is sealed: unseal it from Host Health (or with --auto-unseal keys), then re-run")
        for share in keys:
            # The share goes on stdin (`-` reads it), never on a command line.
            compose.vault(["operator", "unseal", "-"], stdin=share + "\n", check=False)
            if not (vault_status(compose) or {}).get("sealed", True):
                break
    if (vault_status(compose) or {}).get("sealed", True):
        raise InstallError("Vault is still sealed after the key shares; check them")
    if not root:
        raise InstallError("VAULT_TOKEN is empty in the env file; put the root token there and re-run")
    say("Vault unsealed; configuring the certificate authority")
    def vault(args: List[str], benign: str = "") -> None:
        result = compose.vault(args, token=root, check=False)
        if result.returncode != 0 and not (benign and benign in (result.stderr + result.stdout).lower()):
            raise InstallError(f"vault {' '.join(args[:2])} failed")
    vault(["secrets", "enable", "-path=secret", "-version=2", "kv"], benign="already in use")
    vault(["secrets", "enable", "-path=pki_int", "pki"], benign="already in use")
    vault(["secrets", "tune", f"-max-lease-ttl={CA_TTL}", "pki_int"])
    if compose.vault(["read", "pki_int/cert/ca"], token=root, check=False).returncode != 0:
        vault(["write", "pki_int/root/generate/internal", f"common_name={CA_COMMON_NAME}", f"ttl={CA_TTL}"])
    vault(["write", "pki_int/roles/lxd", "allow_any_name=true", f"max_ttl={ROLE_MAX_TTL}"])
    say("Vault PKI ready (role lxd)")


def wait_healthy(compose: Compose, service: str, seconds: int = 300) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        result = compose("ps", "--format", "json", service, quiet=True, check=False)
        text = result.stdout.strip()
        rows = [json.loads(line) for line in text.splitlines() if line.startswith("{")] if text else []
        if rows and all(r.get("Health") == "healthy" for r in rows):
            return True
        time.sleep(5)
    return False


# -- commands -----------------------------------------------------------------------------------

def cmd_env(args) -> int:
    write_env(args.env_file, host=check_host(args.host), port=args.port, flow=args.flow, auto_unseal=args.auto_unseal,
              compose_copy=args.compose_copy)
    return 0


def cmd_install(args) -> int:
    host = check_host(args.host)
    preflight()
    write_env(args.env_file, host=host, port=args.port, flow=args.flow, auto_unseal=args.auto_unseal)
    prepare_config(host)
    compose = Compose(args.project, args.env_file)
    if not args.skip_pull:
        say("pulling images")
        compose("pull", "--quiet", "--ignore-pull-failures", quiet=True, check=False)
    compose("up", "-d", "postgres", "redis", "vault", quiet=True)
    setup_vault(compose, args.env_file, auto_unseal=args.auto_unseal, shares=args.shares, threshold=args.threshold)
    say("starting Orcastra Mini")
    compose("up", "-d", quiet=True)
    if not wait_healthy(compose, "backend"):
        raise InstallError("the backend did not become healthy; see: make mini-logs")
    url = parse_env(open(args.env_file, encoding="utf-8").read())["NEXTAUTH_URL"]
    say(f"Orcastra Mini is up at {url}")
    print("    Enroll the first Administrator from this network: open the address with a client")
    print(f"    certificate and paste BOOTSTRAP_ADMIN_TOKEN from {_shown(args.env_file)}.")
    if args.flow:
        print("    Then connect Orcastra Flow in Settings > Orcastra Flow (add-on Official dari Orcastra).")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="mini/install.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command")
    for name in ("install", "env"):
        p = sub.add_parser(name)
        p.add_argument("--host", required=True, help="the address operators open (IP or name)")
        p.add_argument("--port", type=int, default=6969)
        p.add_argument("--env-file", default=os.path.join(ROOT, ".env.mini"))
        p.add_argument("--flow", action="store_true", help="start the Orcastra Flow agent (compose profile flow)")
        p.add_argument("--auto-unseal", action="store_true",
                       help="keep Vault key shares on this host and unseal after restarts (weaker)")
        if name == "env":
            p.add_argument("--no-compose-copy", dest="compose_copy", action="store_false",
                           help="do not also write .env (the compose file's env_file)")
        if name == "install":
            p.add_argument("--project", default="orcastra-mini")
            p.add_argument("--shares", type=int, default=5)
            p.add_argument("--threshold", type=int, default=3)
            p.add_argument("--skip-pull", action="store_true")
    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(["install"] + list(argv if argv is not None else sys.argv[1:]))
    if not 1 <= args.port <= 65535:
        parser.error("--port must be 1..65535")
    try:
        return cmd_install(args) if args.command == "install" else cmd_env(args)
    except InstallError as exc:
        print(f"!! {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
