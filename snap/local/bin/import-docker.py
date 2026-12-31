"""The settings, secrets and files of an Orcastra Mini Docker export, for `orcastra import-docker`.

    import-docker.py unpack BUNDLE FOLDER   check the bundle, and print how many Vault secrets it holds
    import-docker.py ready                  OpenBao can take the secrets
    import-docker.py apply FOLDER           from here on the install changes

The Docker values win: the encryption key under secret/orcastra/encryption-key must be the one the
database rows were encrypted with. Values are never printed.
"""

import fcntl
import json
import os
import shlex
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import internal

D = os.environ["SNAP_COMMON"]
ENV_FILE = os.path.join(D, "orcastra.env")

# Must match KEEP_ENV of orcastra-export-docker.py; anything else in env.json is ignored.
ALLOWED = {
    "SECRET_KEY", "LOCAL_JWT_SECRET", "NEXTAUTH_SECRET", "REDIS_ENCRYPTION_KEY",
    "LOCAL_JWT_TTL_SECONDS", "CLIENT_CERT_TTL_DAYS", "CERT_SELF_RENEW_ENABLED",
    "AUTH_MODE", "AUDIT_DB_ENABLED", "AUDIT_DB_RETENTION_DAYS", "VAULT_PKI_ROLE",
    "AUTHENTIK_ISSUER", "AUTHENTIK_CLIENT_ID", "AUTHENTIK_CLIENT_SECRET",
    "AUTHENTIK_API_URL", "AUTHENTIK_API_TOKEN", "PUBLIC_DASHBOARD_URL", "ORCASTRA_DOMAIN",
}


def log(msg):
    print(f"[orcastra:import] {msg}", file=sys.stderr)


def read_env_lines():
    # Not splitlines(), which ends a line at more characters than the shell that reads this file does.
    with open(ENV_FILE, encoding="utf-8") as fh:
        return fh.read().removesuffix("\n").split("\n")


def env_value(lines, key):
    for line in lines:
        if line.startswith(key + "="):
            v = line.split("=", 1)[1]
            try:
                parts = shlex.split(v)
                return parts[0] if parts else ""
            except ValueError:
                return v
    return ""


def merge_env(bundle):
    # The launchers write this file too (locked_env in common.sh).
    with open(os.path.join(D, ".env.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _merge_env(bundle)


def _merge_env(bundle):
    incoming = settings(bundle)
    lines = read_env_lines()
    for key, value in incoming.items():
        new = f"{key}={shlex.quote(value)}"
        for i, line in enumerate(lines):
            if line.startswith(key + "="):
                lines[i] = new
                break
        else:
            lines.append(new)
    # Administrators come with the database: the first-Administrator window stays closed.
    lines = [l for l in lines if not l.startswith("BOOTSTRAP_ADMIN_TOKEN=")] + ["BOOTSTRAP_ADMIN_TOKEN="]
    tmp = ENV_FILE + ".import"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, ENV_FILE)
    log(f"merged {len(incoming)} settings into {ENV_FILE}")


def bao(method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{internal.BAO_URL}/v1/{path}", data=data, method=method,
                                 headers={"X-Vault-Token": token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def unpack(bundle, folder):
    """Python and not tar, which opens the files of a subfolder in a way the sandbox refuses. The `data`
    filter keeps every entry inside the folder. A link would point somewhere else once `place` moved it.

    Everything that can be wrong with a bundle is found here, while the install is still as it was."""
    try:
        with tarfile.open(bundle) as archive:
            for entry in archive:
                if not (entry.isreg() or entry.isdir()):
                    sys.exit(f"refusing the bundle: {entry.name!r} is not a file or a folder")
            archive.extractall(folder, filter="data")
    except tarfile.FilterError as exc:
        sys.exit(f"refusing the bundle: {exc}")
    except (tarfile.TarError, EOFError, ValueError) as exc:
        sys.exit(f"the bundle cannot be read: {exc}")
    except OSError as exc:
        sys.exit(f"the bundle could not be unpacked: {exc.strerror or exc}")
    for name in ("manifest.json", "db.dump", "vault-kv.json", "env.json"):
        if not (Path(folder) / name).is_file():
            sys.exit(f"this is not an Orcastra export: {name} is missing")
    settings(folder)
    return len(secrets(folder))


def _entries(folder, name):
    try:
        found = json.loads((Path(folder) / name).read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as exc:
        sys.exit(f"{name} in the bundle cannot be read: {exc}")
    if not isinstance(found, dict):
        sys.exit(f"{name} in the bundle does not hold what an export writes there")
    return found


def settings(folder):
    found = {key: value for key, value in _entries(folder, "env.json").items() if key in ALLOWED}
    for key, value in found.items():
        # The settings file is read by a shell, line by line.
        if not isinstance(value, str) or not value.isprintable():
            sys.exit(f"refusing {key} in env.json: it is not one line of text")
    return found


def secrets(folder):
    kv = _entries(folder, "vault-kv.json")
    for path, data in kv.items():
        if not path.isprintable() or any(part in ("", ".", "..") for part in path.split("/")):
            sys.exit(f"refusing odd secret path in the bundle: {path!r}")
        if not isinstance(data, dict):
            sys.exit(f"vault-kv.json in the bundle has no fields for {path!r}")
    return kv


def vault_token():
    token = env_value(read_env_lines(), "VAULT_TOKEN")
    if not token:
        sys.exit("OpenBao has no token yet: start the snap once (sudo snap start orcastra) and retry")
    return token


def ready():
    if bao("GET", "sys/seal-status", vault_token()).get("sealed"):
        sys.exit("OpenBao is sealed: sudo snap restart orcastra.backend, then retry")


def import_kv(folder):
    token, kv = vault_token(), secrets(folder)
    for path, data in kv.items():
        bao("POST", f"secret/data/{urllib.parse.quote(path)}", token, {"data": data})
    log(f"wrote {len(kv)} secrets to OpenBao secret/")


def place(folder):
    """config/ and uploads/ among what is there; a file of the same name is replaced."""
    moved = 0
    for name in ("config", "uploads"):
        start = Path(folder) / name
        for source in sorted(start.rglob("*")):
            target = Path(D) / name / source.relative_to(start)
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                source.replace(target)
                moved += 1
    log(f"moved {moved} files into config/ and uploads/")
    return moved


def main(argv):
    step, *rest = argv
    try:
        if step == "unpack":
            print(unpack(*rest))
        elif step == "ready":
            ready()
        elif step == "apply":
            merge_env(*rest)
            import_kv(*rest)
            place(*rest)
        else:
            sys.exit(__doc__)
    except urllib.error.HTTPError as exc:
        sys.exit(f"OpenBao refused: HTTP {exc.code}")
    except (OSError, ValueError) as exc:
        sys.exit(f"{step} failed: {exc}")


if __name__ == "__main__":
    main(sys.argv[1:])
