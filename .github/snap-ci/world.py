#!/usr/bin/env python3
"""A small Orcastra Mini install to update, revert and restore: what CI puts in it and what must survive.

    world.py seed      Administrator, Partner, Tenant, a real LXD cluster on this host, two API keys,
                       one of them made by an Administrator who was revoked afterwards
    world.py record    write what the install holds now to $WORLD/before.json
    world.py check     compare with the record, sign in as everybody, use the cluster and the keys

Runs as root on the host, outside the snap. Standard library plus the curl, openssl, psql and lxc
commands. State (certificates, keys) stays in $WORLD, default /root/world.
"""

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

COMMON = "/var/snap/orcastra/common"
WORLD = os.environ.get("WORLD", "/root/world")
PORT = os.environ.get("HTTPS_PORT", "6969")
BASE = f"https://127.0.0.1:{PORT}/api/v1"
CLUSTER = "ci-lxd"
PARTNER, TENANT, LEAVER = "ci-partner@example.org", "ci-tenant@example.org", "ci-leaver@example.org"
# Rewritten by the running application, so a difference is not a loss.
VOLATILE_COLUMNS = {"updated_at", "last_used_at", "last_seen_at", "last_login_at", "last_login_ip", "last_sign_in_at", "synced_at"}
# The queue that takes away what a removed person left: the running application works through it.
PROGRESS_COLUMNS = {"access_endings": {"state", "reason", "kept_keys", "attempts", "last_attempt_at", "next_attempt_at",
                                       "settled_at", "locked_by", "lease_until"}}
# Leases the running services renew and the head of the audit chain, which `verify` checks.
VOLATILE_TABLES = {"alembic_version", "task_follower_clusters", "audit_log_anchor"}
FAILED = []


def check(what, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail and not ok else ""), flush=True)
    if not ok:
        FAILED.append(what)
    return ok


def run(*args, stdin=None, ok=True):
    done = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=300)
    if ok and done.returncode != 0:
        raise SystemExit(f"{args[0]} {args[1] if len(args) > 1 else ''} failed: {(done.stderr or done.stdout)[-500:]}")
    return done.stdout


def path(name):
    return os.path.join(WORLD, name)


def save(name, content, mode="w"):
    fd = os.open(path(name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, mode) as fh:
        fh.write(content)


def load(name):
    with open(path(name)) as fh:
        return json.load(fh)


def pem(name, p12, password):
    save(f"{name}.p12", p12, "wb")
    save(f"{name}.pem", run("openssl", "pkcs12", "-in", path(f"{name}.p12"), "-passin", f"pass:{password}", "-nodes"))


def request(method, url, body=None, headers=None, cert=None, timeout=90):
    """(status, body, headers). The server certificate is self-signed, which is not what is tested."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    if cert:
        context.load_cert_chain(path(f"{cert}.pem"))
    req = urllib.request.Request(url if url.startswith("http") else BASE + url, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, context=context, timeout=timeout) as res:
            raw, status, got = res.read(), res.status, res.headers
    except urllib.error.HTTPError as exc:
        raw, status, got = exc.read(), exc.code, exc.headers
    except (OSError, ssl.SSLError) as exc:
        return 0, str(exc), {}
    try:
        return status, json.loads(raw), got
    except ValueError:
        return status, raw, got


def sign_in(who):
    status, body, _ = request("POST", "/auth/cert-login", cert=who)
    return status, body


def call(who, method, url, body=None, want=(200, 201), raw=False):
    status, session = sign_in(who)
    if status != 200:
        raise SystemExit(f"sign-in as {who} answered {status}: {session}")
    status, answer, headers = request(method, url, body, {"Authorization": f"Bearer {session['access_token']}"}, cert=who)
    if status not in want:
        raise SystemExit(f"{method} {url} as {who} answered {status}: {str(answer)[:400]}")
    return (answer, headers) if raw else answer


def with_key(key):
    status, body, _ = request("GET", f"/integrations/instances?cluster_id={CLUSTER}",
                              headers={"X-API-Key-ID": key["api_key_id"], "X-API-Key-Secret": key["api_key_secret"]})
    return status, body


def wait_up(seconds=int(os.environ.get("WAIT", "420"))):
    ends = time.time() + seconds
    while time.time() < ends:
        if request("GET", "/auth/cert-status", timeout=5)[0] == 200 and \
                request("GET", f"https://127.0.0.1:{PORT}/healthz", timeout=5)[0] == 200:
            return True
        time.sleep(2)
    return False


def setting(name):
    with open(f"{COMMON}/orcastra.env") as fh:
        return next((line.split("=", 1)[1].strip() for line in fh if line.startswith(name + "=")), "")


def sql(statement):
    env = {**os.environ, "PGPASSWORD": setting("POSTGRES_PASSWORD")}
    # 1.0.0 listens on loopback, later versions on a socket.
    sock = f"{COMMON}/run/sock"
    at = sock if os.path.exists(f"{sock}/.s.PGSQL.54329") else "127.0.0.1"
    done = subprocess.run(["psql", "-h", at, "-p", "54329", "-U", "orcastra", "-d", "orcastra", "-At", "-v",
                           "ON_ERROR_STOP=1", "-c", statement], capture_output=True, text=True, env=env, timeout=60)
    if done.returncode != 0:
        raise SystemExit(f"psql: {done.stderr[-300:]}")
    return done.stdout


def bao(what):
    with open(f"{COMMON}/secrets/openbao-init.json") as fh:
        token = json.load(fh)["root_token"]
    port = 334 if subprocess.run(["ss", "-ltnH", "sport = :334"], capture_output=True).stdout else 18200
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/{what}", headers={"X-Vault-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return json.load(res)
    except urllib.error.HTTPError:
        return None


def sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else json.dumps(value, sort_keys=True).encode()).hexdigest()


def operator(email, role, name, organization=None, by="admin"):
    body = {"email": email, "display_name": name, "role": role}
    if organization is not None:
        body["organization_id"] = organization
    p12, headers = call(by, "POST", "/operators", body, raw=True)
    pem(name, p12, headers["X-P12-Password"])


def api_key(who, name):
    made = call(who, "POST", "/integrations/api-keys", {
        "name": name, "app_name": name, "app_type": "custom", "capabilities": ["inventory.read"], "expire_days": 30,
        "cluster_permissions": [{"cluster_id": CLUSTER, "permissions": ["read"], "projects": ["*"]}]})
    save(f"{name}.json", json.dumps({k: made[k] for k in ("api_key_id", "api_key_secret")}))
    return made


def revoke(email):
    found = next(o for o in call("admin", "GET", "/operators") if o["email"] == email)
    call("admin", "PATCH", f"/operators/{found['uuid']}", {"status": "revoked"})


def seed():
    os.makedirs(WORLD, mode=0o700, exist_ok=True)
    if not wait_up():
        raise SystemExit("the dashboard did not come up")
    out = run("orcastra", "bootstrap-admin", "ci-admin")
    with open(f"{COMMON}/admin.p12", "rb") as fh:
        pem("admin", fh.read(), re.search(r"Password:\s+(\S+)", out).group(1))
    if not wait_up():
        raise SystemExit("the dashboard did not come back after bootstrap-admin")
    operator(PARTNER, "partner", "partner")
    operator(LEAVER, "admin", "leaver")
    organization = call("partner", "POST", "/organizations", {"name": "CI Organization", "description": "CI"})["id"]
    operator(TENANT, "tenant", "tenant", organization, by="partner")

    made = call("partner", "POST", "/clusters/register", {
        "cluster_id": CLUSTER, "display_name": "CI LXD", "endpoint": "https://127.0.0.1:8443"})
    save("cluster.crt", made["certificate"])
    run("lxc", "config", "trust", "add", path("cluster.crt"), "--name", "orcastra-ci")
    trusted = call("partner", "POST", "/clusters/check-auth", {"cluster_id": CLUSTER})
    check("the LXD on this host is registered and answers", trusted.get("authenticated") is True, trusted)
    policy = call("partner", "POST", "/tenant-access/policies", {
        "name": "ci-view", "description": "CI", "organization_id": organization, "is_default": False,
        "rules": [{"cluster_id": CLUSTER, "project_name": "default", "instance_name": "*", "permissions": ["view"]}]})
    call("partner", "POST", "/tenant-access/assignments",
         {"policy_id": policy["id"], "user_email": TENANT, "organization_id": organization})
    api_key("partner", "partner-key")
    api_key("leaver", "leaver-key")
    check("both API keys read the cluster", with_key(load("partner-key.json"))[0] == with_key(load("leaver-key.json"))[0] == 200)
    # Somebody who left before the update: their certificate stops, their key is what the update inherits.
    revoke(LEAVER)
    check("a revoked Administrator cannot sign in", sign_in("leaver")[0] in (401, 403))


def tables():
    """Every row by primary key, as a digest of the columns it has now."""
    names = sql("select c.relname, string_agg(a.attname, ',' order by a.attnum) from pg_index i "
                "join pg_class c on c.oid = i.indrelid join pg_namespace n on n.oid = c.relnamespace "
                "join pg_attribute a on a.attrelid = c.oid and a.attnum = any(i.indkey) "
                "where i.indisprimary and n.nspname = 'public' group by 1 order by 1").split()
    keys = dict(line.split("|") for line in names)
    return {table: key for table, key in keys.items() if table not in VOLATILE_TABLES}


def rows(table, key, columns):
    listed = ",".join(f'"{c}"' for c in columns)
    out = sql(f"select concat_ws('/', {','.join(f'\"{k}\"::text' for k in key.split(','))}) || '|' || md5(row({listed})::text) from \"{table}\"")
    return dict(line.rsplit("|", 1) for line in out.splitlines())


def record():
    data = {}
    for table, key in tables().items():
        columns = [c for c in sql(f"select attname from pg_attribute where attrelid='\"{table}\"'::regclass and attnum>0 "
                                  "and not attisdropped order by attnum").split()
                   if c not in VOLATILE_COLUMNS | PROGRESS_COLUMNS.get(table, set())]
        data[table] = {"key": key, "columns": columns, "rows": rows(table, key, columns)}
    with open(f"{COMMON}/certs/server.crt", "rb") as fh:
        certificate = sha(fh.read())
    audit = json.loads(sql("select json_build_object('rows', count(*), 'last', max(id)) from audit_log"))
    save("before.json", json.dumps({
        "tables": data, "server_certificate": certificate, "ca": sha(bao("pki_int/cert/ca")["data"]["certificate"]),
        "encryption_key": sha((bao("secret/data/orcastra/encryption-key") or {}).get("data", {}).get("data")),
        "schema": sql("select string_agg(version_num, ',') from alembic_version").strip(), "audit": audit}))
    print(f"recorded {len(data)} tables, {sum(len(t['rows']) for t in data.values())} rows, schema {load('before.json')['schema']}")


def verify_audit():
    status = call("admin", "GET", "/audit-log/verify")
    return status.get("valid") is True, status


def check_all():
    before = load("before.json")
    if not check("the dashboard answers", wait_up()):
        return
    lost, changed = [], []
    for table, was in before["tables"].items():
        now = rows(table, was["key"], was["columns"])
        gone = [k for k in was["rows"] if k not in now]
        if gone:
            lost.append(f"{table}: {len(gone)} of {len(was['rows'])}")
        moved = [k for k, digest in was["rows"].items() if k in now and now[k] != digest]
        if moved:
            changed.append(f"{table}: {len(moved)}")
    check("no row is gone", not lost, "; ".join(lost))
    check("no row changed", not changed, "; ".join(changed))
    with open(f"{COMMON}/certs/server.crt", "rb") as fh:
        check("the server certificate is the same", sha(fh.read()) == before["server_certificate"])
    check("the CA is the same", sha(bao("pki_int/cert/ca")["data"]["certificate"]) == before["ca"])
    check("the encryption key is the same",
          sha((bao("secret/data/orcastra/encryption-key") or {}).get("data", {}).get("data")) == before["encryption_key"])
    for who, role in (("admin", "admin"), ("partner", "partner"), ("tenant", "tenant")):
        status, session = sign_in(who)
        check(f"the {role} signs in with the certificate from before", status == 200 and session.get("role") == role, session)
    check("the revoked Administrator still cannot sign in", sign_in("leaver")[0] in (401, 403))
    print(f"  INFO  the revoked Administrator's API key answers {with_key(load('leaver-key.json'))[0]}")
    trusted = call("partner", "POST", "/clusters/check-auth", {"cluster_id": CLUSTER})
    check("the cluster still trusts Orcastra", trusted.get("authenticated") is True, trusted)
    status, body = with_key(load("partner-key.json"))
    check("the Partner's API key still reads the cluster", status == 200, body)
    valid, detail = verify_audit()
    check("the audit chain verifies", valid, detail)


def leaver_key():
    return with_key(load("leaver-key.json"))[0]


def features():
    """Pages and rules that behave differently inside the snap."""
    host = call("admin", "GET", "/system/resource-usage")
    check("Dashboard Host reads this host", bool(host.get("disks")) and host["disks"][0]["total"] > 0, host.get("disks"))
    operator("newcomer@example.org", "partner", "newcomer")
    for url in ("/my-keys", "/my-keys/activity", "/my-keys/last-used"):
        status, session = sign_in("newcomer")
        status, body, _ = request("GET", url, None, {"Authorization": f"Bearer {session['access_token']}"}, cert="newcomer")
        check(f"{url} answers a Partner without a cluster", status == 200 and not any(
            isinstance(value, list) and value for value in (body.values() if isinstance(body, dict) else [body])), body)
    for port in (334, 335, 336, 337):
        status, session = sign_in("newcomer")
        status, body, _ = request("POST", "/clusters/register", {
            "cluster_id": f"own-{port}", "display_name": "own", "endpoint": f"https://127.0.0.1:{port}",
        }, {"Authorization": f"Bearer {session['access_token']}"}, cert="newcomer")
        check(f"port {port} of the dashboard is no cluster", status == 422, body)
    # A removal that met a sealed OpenBao is tried again after 15 s, 1 min and 5 min.
    ends = time.time() + 420
    while leaver_key() != 401 and time.time() < ends:
        time.sleep(3)
    check("the API key of a revoked Administrator ends", leaver_key() == 401)
    check("and nobody else's", with_key(load("partner-key.json"))[0] == 200)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if os.geteuid() != 0 or command not in ("seed", "record", "check", "features"):
        raise SystemExit(__doc__)
    {"seed": seed, "record": record, "check": check_all, "features": features}[command]()
    if FAILED:
        raise SystemExit(f"{len(FAILED)} failed")
