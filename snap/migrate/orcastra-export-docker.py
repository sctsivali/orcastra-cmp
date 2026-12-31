#!/usr/bin/env python3
"""Export an Orcastra Mini Docker install into a bundle the snap imports.

Run as root on the Docker host, in or pointing at the compose directory:

    sudo python3 orcastra-export-docker.py --compose-dir /opt/orcastra-mini --out /root/orcastra-export.tar.gz

The bundle holds:
  db.dump          pg_dump -Fc of the application database
  vault-kv.json    every secret under the kv-v2 mount secret/ (latest version), incl. the encryption key
  env.json         the settings the snap keeps (secrets included: the file is root-only)
  config/          the backend's /app/config (node_metadata.json, ...)
  uploads/         uploaded images and ISOs (skip with --no-uploads)
  manifest.json    versions, counts and what was not exported

It only reads: nothing in the Docker install changes, unless --stop is given, which stops the
backend and frontend first so the database cannot change during the export (cutover).
The Vault token never leaves the backend container: the KV walk runs inside it.
"""

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

# Settings carried over. Everything else the snap derives itself (database URL, Vault address
# and token, public URLs, ports) or are Docker-only knobs.
KEEP_ENV = [
    "SECRET_KEY", "LOCAL_JWT_SECRET", "NEXTAUTH_SECRET", "REDIS_ENCRYPTION_KEY",
    "LOCAL_JWT_TTL_SECONDS", "CLIENT_CERT_TTL_DAYS", "CERT_SELF_RENEW_ENABLED",
    "AUTH_MODE", "AUDIT_DB_ENABLED", "AUDIT_DB_RETENTION_DAYS", "VAULT_PKI_ROLE",
    "AUTHENTIK_ISSUER", "AUTHENTIK_CLIENT_ID", "AUTHENTIK_CLIENT_SECRET",
    "AUTHENTIK_API_URL", "AUTHENTIK_API_TOKEN", "PUBLIC_DASHBOARD_URL", "ORCASTRA_DOMAIN",
]

# Runs inside the backend container, which already holds VAULT_ADDR and VAULT_TOKEN.
KV_WALK = r'''
import json, os, sys, urllib.request, urllib.error
addr = os.environ["VAULT_ADDR"].rstrip("/"); tok = os.environ["VAULT_TOKEN"]
def call(method, path):
    req = urllib.request.Request(addr + "/v1/" + path, method=method, headers={"X-Vault-Token": tok})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
seal = call("GET", "sys/seal-status")
if seal is None or seal.get("sealed"):
    sys.exit("Vault is sealed: unseal it (Host Health) and run the export again")
mounts = call("GET", "sys/mounts") or {}
mounts = mounts.get("data", mounts)
out = {"mounts": {k: v.get("type") for k, v in mounts.items() if isinstance(v, dict)}, "kv": {}}
def walk(prefix):
    res = call("LIST", "secret/metadata/" + prefix)
    for key in ((res or {}).get("data") or {}).get("keys", []):
        if key.endswith("/"):
            walk(prefix + key)
        else:
            got = call("GET", "secret/data/" + prefix + key)
            if got and got.get("data") and got["data"].get("data") is not None:
                out["kv"][prefix + key] = got["data"]["data"]
walk("")
json.dump(out, sys.stdout)
'''


def die(msg):
    sys.exit(f"orcastra-export: {msg}")


def compose(cdir, *args, **kw):
    return subprocess.run(["docker", "compose", *args], cwd=cdir, check=True, **kw)


def read_env(path):
    env = {}
    with open(path) as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.lstrip().startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            env[k.strip()] = v
    return env


def copy_files(src, dst):
    """Files and folders. The import refuses links: what they point to is not in the bundle."""
    def links(folder, names):
        found = [n for n in names if os.path.islink(os.path.join(folder, n))]
        for n in found:
            print(f"  left out, a link: {os.path.join(folder, n)}")
        return found

    shutil.copytree(src, dst, ignore=links)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--compose-dir", default="/opt/orcastra-mini")
    ap.add_argument("--out", required=True, help="bundle path, e.g. /root/orcastra-export.tar.gz")
    ap.add_argument("--stop", action="store_true", help="stop backend and frontend first (cutover)")
    ap.add_argument("--no-uploads", action="store_true", help="leave uploaded images/ISOs out")
    a = ap.parse_args()

    if os.geteuid() != 0:
        die("run as root (sudo)")
    cdir = os.path.abspath(a.compose_dir)
    if not os.path.isfile(os.path.join(cdir, ".env")):
        die(f"no .env in {cdir}")
    if os.path.exists(a.out):
        die(f"{a.out} exists; pick another path")
    env = read_env(os.path.join(cdir, ".env"))
    pg_user, pg_db = env.get("POSTGRES_USER", "orcastra"), env.get("POSTGRES_DB", "orcastra")

    old_umask = os.umask(0o077)
    work = tempfile.mkdtemp(prefix="orcastra-export.")
    try:
        if a.stop:
            print("stopping backend and frontend ...")
            compose(cdir, "stop", "backend", "frontend")
            print("  (start them again with: docker compose start backend frontend)")

        print("dumping the database ...")
        with open(os.path.join(work, "db.dump"), "wb") as fh:
            compose(cdir, "exec", "-T", "postgres", "pg_dump", "-U", pg_user, "-Fc", pg_db, stdout=fh)

        print("reading Vault kv secret/ ...")
        backend = "backend"
        if a.stop:
            # The walk needs a container with the token; run a one-off from the backend image.
            res = compose(cdir, "run", "--rm", "--no-deps", "-T", "--entrypoint", "python3", backend, "-",
                          input=KV_WALK.encode(), stdout=subprocess.PIPE)
        else:
            res = compose(cdir, "exec", "-T", backend, "python3", "-", input=KV_WALK.encode(), stdout=subprocess.PIPE)
        vault = json.loads(res.stdout)
        with open(os.path.join(work, "vault-kv.json"), "w") as fh:
            json.dump(vault["kv"], fh)
        skipped_mounts = sorted(m for m, t in vault["mounts"].items()
                                if m not in ("secret/", "pki_int/", "sys/", "identity/", "cubbyhole/"))

        with open(os.path.join(work, "env.json"), "w") as fh:
            json.dump({k: env[k] for k in KEEP_ENV if env.get(k)}, fh)

        for name, src in (("config", os.path.join(cdir, "config", "backend")),
                          ("uploads", None if a.no_uploads else env.get("UPLOADS_DIR") or "/var/orcastra/uploads")):
            dst = os.path.join(work, name)
            if src and os.path.isdir(src):
                copy_files(src, dst)
            else:
                os.mkdir(dst)

        manifest = {
            "format": 1,
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "app_version": env.get("APP_VERSION", ""),
            "kv_secrets": len(vault["kv"]),
            "env_keys": sorted(k for k in KEEP_ENV if env.get(k)),
            "vault_mounts": vault["mounts"],
            "not_exported": {
                "pki_int": "the Vault CA private key cannot be read back; the snap has its own CA. "
                           "Certificates already issued stay valid where they are trusted.",
                "other_mounts": skipped_mounts,
                "redis": "cache only",
                "nginx_tls": "the snap makes its own certificate; copy yours to certs/ and touch certs/custom",
            },
        }
        with open(os.path.join(work, "manifest.json"), "w") as fh:
            json.dump(manifest, fh, indent=2)

        with tarfile.open(a.out, "w:gz") as tar:
            for name in sorted(os.listdir(work)):
                tar.add(os.path.join(work, name), arcname=name)
        os.chmod(a.out, 0o600)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        os.umask(old_umask)

    print(f"\nwrote {a.out} (root-only; it holds secrets)")
    print(f"  {manifest['kv_secrets']} Vault secrets, {len(manifest['env_keys'])} settings")
    if skipped_mounts:
        print(f"  NOT exported, other Vault mounts: {', '.join(skipped_mounts)}")
    print("Copy it to the snap host into /var/snap/orcastra/common/import/ and run:")
    print("  sudo orcastra import-docker /var/snap/orcastra/common/import/" + os.path.basename(a.out))


if __name__ == "__main__":
    main()
