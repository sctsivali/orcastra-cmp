"""OpenBao first-run and every-start setup for the Orcastra snap.

    bao_bootstrap.py first SOCKET   initialise a new store, before OpenBao opens its port (run-openbao)
    bao_bootstrap.py                unseal and set up, on every start of the backend

Whoever initialises a store gets its key and its root token, so the first happens on a socket only root
can reach. The key and the token go to $SNAP_COMMON/secrets/openbao-init.json (mode 600, root only). The
second unseals with that key when OpenBao is sealed, enables kv-v2 at secret/ and pki at pki_int/,
generates the "Orcastra Mini CA" and the "lxd" role, and writes VAULT_TOKEN into the env file.

This is the installer's convenience mode. To harden, move openbao-init.json off the host: after a
reboot OpenBao then stays sealed until an Administrator unseals it from Host Health.
"""
import fcntl
import http.client
import json
import os
import socket
import sys
import time

import internal

D = os.environ.get("SNAP_COMMON", "")
STORE = os.path.join(D, "openbao", "data")
NOT_OURS = 3  # exit code of `first`: the store was initialised, and not by this snap
INIT_FILE = os.path.join(D, "secrets", "openbao-init.json")
ENV_FILE = os.path.join(D, "orcastra.env")
CA_TTL = "87600h"
ROLE_TTL = "8760h"


def log(msg):
    print(f"[orcastra:bao-bootstrap] {msg}", file=sys.stderr, flush=True)


class _OnSocket(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def call(method, path, token=None, body=None, timeout=30, on=None):
    """The status and the answer. `on` is a socket to use in place of the port."""
    connection = _OnSocket(on, timeout) if on else http.client.HTTPConnection("127.0.0.1", internal.BAO, timeout=timeout)
    headers = {"Content-Type": "application/json", **({"X-Vault-Token": token} if token else {})}
    try:
        connection.request(method, "/v1/" + path, json.dumps(body) if body is not None else None, headers)
        answer = connection.getresponse()
        raw = answer.read()
    except http.client.HTTPException as exc:
        raise OSError(f"OpenBao broke off its answer: {exc!r}") from exc
    finally:
        connection.close()
    try:
        return answer.status, (json.loads(raw) if raw else {})
    except ValueError:
        return answer.status, {"raw": raw.decode(errors="replace")}


def wait_ready(on=None):
    ends = time.monotonic() + 60
    while time.monotonic() < ends:
        try:
            code, st = call("GET", "sys/seal-status", on=on)
            if code == 200:
                return st
        except OSError:
            pass
        time.sleep(0.2)
    raise SystemExit("OpenBao did not answer")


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
    # Not splitlines(), which ends a line at more characters than the shell that reads this file does.
    with open(ENV_FILE, encoding="utf-8") as fh:
        lines = fh.read().removesuffix("\n").split("\n")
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


def keep(init):
    """The only copy of the key: complete under its name, or not there. Never next to another store: a
    snapshot restored while the first start runs brings its own, with its key or only with its token."""
    folder = os.path.dirname(INIT_FILE)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd = os.open(INIT_FILE + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(init, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        if env_get("VAULT_TOKEN"):
            raise FileExistsError
        os.link(INIT_FILE + ".new", INIT_FILE)
    except FileExistsError:
        raise SystemExit("the data was restored while OpenBao started for the first time; starting again on it") from None
    finally:
        os.unlink(INIT_FILE + ".new")
    fd = os.open(folder, os.O_RDONLY)
    os.fsync(fd)
    os.close(fd)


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
            return "down"  # run-openbao opens the port after the store is initialised
        if not st.get("sealed"):
            return "open"
        init = load_init()
        return "unsealed" if init and not unseal(init).get("sealed", True) else "sealed"
    except OSError:
        return "down"


def first(on):
    ours = os.path.exists(INIT_FILE) or bool(env_get("VAULT_TOKEN"))
    if wait_ready(on).get("initialized"):
        if ours:
            return 0
        log("this OpenBao was initialised, but its key is not here: put secrets/openbao-init.json back, or, "
            "if nobody has it, remove the snap with --purge and install it again")
        return NOT_OURS
    if ours:
        raise SystemExit("OpenBao is empty, but this install has the key or the token of another store. "
                         "Restore a backup (sudo orcastra backups), or a snapshot (sudo snap saved orcastra)")
    log("initialising OpenBao (1 unseal key, stored in secrets/openbao-init.json)")
    # While this is there and the key is not, what the store holds can never be opened: run-openbao starts over.
    os.makedirs(STORE, exist_ok=True)
    begun = os.path.join(STORE, ".first")
    with open(begun, "w", encoding="utf-8") as fh:
        os.fsync(fh.fileno())
    code, res = call("POST", "sys/init", body={"secret_shares": 1, "secret_threshold": 1}, on=on, timeout=300)
    if code != 200:
        raise SystemExit(f"sys/init failed: HTTP {code}")
    keep({"unseal_keys_b64": res["keys_base64"], "root_token": res["root_token"], "key_threshold": 1})
    os.unlink(begun)
    return 0


def wait_active():
    """Right after it is unsealed OpenBao answers, and has no mounts yet."""
    ends = time.monotonic() + 60
    while time.monotonic() < ends:
        if call("GET", "sys/health")[0] == 200:
            return
        time.sleep(0.2)
    raise SystemExit("OpenBao is unsealed and did not get ready")


def main(argv):
    if argv[:1] == ["first"]:
        return first(argv[1])
    st = wait_ready()
    init = load_init()

    if not st.get("initialized"):
        raise SystemExit("OpenBao is not initialised, which its own start does: sudo snap restart orcastra.openbao")
    if not init and not env_get("VAULT_TOKEN"):
        raise SystemExit("this OpenBao was not set up by the snap, or its key was lost (secrets/openbao-init.json)")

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
    wait_active()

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
    sys.exit(main(sys.argv[1:]))
