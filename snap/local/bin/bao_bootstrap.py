"""OpenBao first-run and every-start setup for the Orcastra snap.

First run: initialise with one unseal key, store the key and root token in
$SNAP_COMMON/secrets/openbao-init.json (mode 600, root only), enable kv-v2 at secret/ and pki at
pki_int/, generate the "Orcastra Mini CA" and the "lxd" role, and write VAULT_TOKEN into the env
file. Every start: unseal with the stored key when OpenBao is sealed.

This is the installer's convenience mode. To harden, move openbao-init.json off the host: after a
reboot OpenBao then stays sealed until an Administrator unseals it from Host Health.
"""
import fcntl
import json
import os
import sys
import time
import urllib.error
import urllib.request

import internal

D = os.environ.get("SNAP_COMMON", "")
ADDR = internal.BAO_URL
INIT_FILE = os.path.join(D, "secrets", "openbao-init.json")
ENV_FILE = os.path.join(D, "orcastra.env")
CA_TTL = "87600h"
ROLE_TTL = "8760h"


def log(msg):
    print(f"[orcastra:bao-bootstrap] {msg}", file=sys.stderr, flush=True)


def call(method, path, token=None, body=None, ok=(200, 204), timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ADDR + "/v1/" + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Vault-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"raw": raw.decode(errors="replace")}
        if e.code in ok:
            return e.code, payload
        return e.code, payload


def wait_ready():
    for _ in range(60):
        try:
            code, st = call("GET", "sys/seal-status")
            if code == 200:
                return st
        except OSError:
            pass
        time.sleep(1)
    raise SystemExit("OpenBao did not answer on " + ADDR)


def env_get(key):
    try:
        for line in open(ENV_FILE, encoding="utf-8"):
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def env_set(key, value):
    # The launchers write this file too (locked_env in common.sh).
    with open(os.path.join(D, ".env.lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _env_set(key, value)


def _env_set(key, value):
    lines = open(ENV_FILE, encoding="utf-8").read().splitlines()
    out, seen = [], False
    for line in lines:
        if line.startswith(key + "="):
            out.append(f"{key}={value}")
            seen = True
        else:
            out.append(line)
    if not seen:
        out.append(f"{key}={value}")
    tmp = ENV_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(tmp, ENV_FILE)


def load_init():
    try:
        return json.load(open(INIT_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return None


def unseal(init):
    """Use the stored keys; the seal status afterwards."""
    st = {"sealed": True}
    for key in init["unseal_keys_b64"]:
        code, st = call("POST", "sys/unseal", body={"key": key})
        if code == 200 and not st.get("sealed"):
            break
    return st


def unseal_if_sealed():
    """open, unsealed (by this call), sealed (no stored key, or it does not fit) or down."""
    try:
        code, st = call("GET", "sys/seal-status", timeout=5)
        if code != 200 or not st.get("initialized"):
            return "down"  # not initialised yet: the backend's start does that
        if not st.get("sealed"):
            return "open"
        init = load_init()
        return "unsealed" if init and not unseal(init).get("sealed", True) else "sealed"
    except OSError:
        return "down"


def main():
    st = wait_ready()
    init = load_init()

    if not st.get("initialized"):
        log("initialising OpenBao (1 unseal key, stored in secrets/openbao-init.json)")
        code, res = call("POST", "sys/init", body={"secret_shares": 1, "secret_threshold": 1})
        if code != 200:
            raise SystemExit(f"sys/init failed: HTTP {code}")
        init = {"unseal_keys_b64": res["keys_base64"], "root_token": res["root_token"], "key_threshold": 1}
        os.makedirs(os.path.dirname(INIT_FILE), mode=0o700, exist_ok=True)
        fd = os.open(INIT_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(init, fh, indent=2)
        st = wait_ready()

    if st.get("sealed"):
        if not init:
            log("OpenBao is sealed and no stored key exists; unseal it from Host Health")
            return 0
        st = unseal(init)
        if st.get("sealed", True):
            raise SystemExit("OpenBao is still sealed after using the stored key")
        log("OpenBao unsealed")

    root = (init or {}).get("root_token")
    if not root:
        return 0

    # PKI and KV, idempotent.
    code, mounts = call("GET", "sys/mounts", token=root)
    have = set((mounts.get("data") or mounts).keys()) if code == 200 else set()
    if "secret/" not in have:
        call("POST", "sys/mounts/secret", token=root, body={"type": "kv", "options": {"version": "2"}})
    if "pki_int/" not in have:
        call("POST", "sys/mounts/pki_int", token=root, body={"type": "pki"})
    call("POST", "sys/mounts/pki_int/tune", token=root, body={"max_lease_ttl": CA_TTL})
    code_ca, ca = call("GET", "pki_int/cert/ca", token=root)
    if code_ca != 200 or not ((ca.get("data") or {}).get("certificate") or "").strip():
        code, res = call("POST", "pki_int/root/generate/internal", token=root,
                         body={"common_name": "Orcastra Mini CA", "ttl": CA_TTL})
        if code != 200:
            raise SystemExit(f"generating the PKI root failed: HTTP {code} {res}")
        log("generated the Orcastra Mini CA")
    code, res = call("POST", "pki_int/roles/lxd", token=root,
                     body={"allow_any_name": True, "max_ttl": ROLE_TTL})
    if code not in (200, 204):
        raise SystemExit(f"writing the PKI role failed: HTTP {code} {res}")

    if env_get("VAULT_TOKEN") != root:
        env_set("VAULT_TOKEN", root)
        log("wrote VAULT_TOKEN to the env file")
    return 0


if __name__ == "__main__":
    sys.exit(main())
