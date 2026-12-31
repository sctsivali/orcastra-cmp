#!/bin/bash
# CI: move a (stand-in) Orcastra Mini Docker install into a fresh snap and check nothing is lost.
# The stand-in is built from the running snap itself: its database (with the enrolled
# Administrator) and its OpenBao secrets (with the encryption key) go into Docker postgres:17
# and hashicorp/vault:1.17, exactly where a Docker Mini keeps them.
set -euo pipefail
SNAPFILE="$1"
C=/var/snap/orcastra/common
root_token() { sudo python3 -c 'import json;print(json.load(open("/var/snap/orcastra/common/secrets/openbao-init.json"))["root_token"])'; }
envval() { sudo grep "^$1=" "$C/orcastra.env" | cut -d= -f2-; }

tok="$(root_token)"; echo "::add-mask::$tok"
pgpw="$(envval POSTGRES_PASSWORD)"; echo "::add-mask::$pgpw"
secret_key="$(envval SECRET_KEY)"; echo "::add-mask::$secret_key"

# The key the database rows are encrypted with, to compare after the move (hash only).
key_hash() { # $1 addr $2 token
  { curl -fsS -H "X-Vault-Token: $2" "$1/v1/secret/data/orcastra/encryption-key" 2>/dev/null || echo '{}'; } \
    | python3 -c 'import json,sys,hashlib;d=json.load(sys.stdin).get("data");print(hashlib.sha256(json.dumps(d["data"],sort_keys=True).encode()).hexdigest() if d else "none")'
}
before="$(key_hash http://127.0.0.1:334 "$tok")"
echo "encryption key (sha256) before: ${before:0:12}"

mkdir -p /tmp/fake && cd /tmp/fake
fpw="$(openssl rand -hex 16)"
cat >.env <<ENV
POSTGRES_USER=orcastra
POSTGRES_PASSWORD=$fpw
POSTGRES_DB=orcastra
SECRET_KEY=$secret_key
AUTHENTIK_CLIENT_ID=ci-marker
APP_VERSION=1.0.0
UPLOADS_DIR=/tmp/fake/uploads
ENV
# Files as the backend keeps them: in folders, owned by its own user.
mkdir -p config/backend/deep uploads/iso
echo '{"ci": "metadata"}' >config/backend/node_metadata.json
echo deep >config/backend/deep/note.txt
head -c 3M /dev/urandom >uploads/iso/ci.iso
sudo chown -R 1000:1000 config uploads
cat >docker-compose.yml <<'YML'
services:
  postgres:
    image: postgres:17-alpine
    environment: {POSTGRES_USER: orcastra, POSTGRES_PASSWORD: "${POSTGRES_PASSWORD}", POSTGRES_DB: orcastra}
  vault:
    image: hashicorp/vault:1.17
    command: server -dev -dev-root-token-id=citoken -dev-listen-address=0.0.0.0:8200
    cap_add: [IPC_LOCK]
    ports: ["127.0.0.1:18299:8200"]
  backend:
    image: python:3.12-alpine
    command: sleep infinity
    environment: {VAULT_ADDR: "http://vault:8200", VAULT_TOKEN: citoken}
YML
docker compose up -d --quiet-pull
for i in $(seq 1 60); do docker compose exec -T postgres pg_isready -U orcastra -q && break; sleep 2; done
for i in $(seq 1 60); do curl -fsS -o /dev/null http://127.0.0.1:18299/v1/sys/health && break; sleep 2; done

docker run --rm -v "$C/run/sock:/sock" -e PGPASSWORD="$pgpw" postgres:17-alpine \
  pg_dump -h /sock -p 54329 -U orcastra -Fc orcastra >/tmp/snap.dump
docker compose exec -T postgres pg_restore -U orcastra -d orcastra --no-owner --exit-on-error </tmp/snap.dump

# Copy every kv secret from OpenBao into the stand-in Vault, plus a marker.
SRC_TOKEN="$tok" python3 - <<'PY'
import json, os, urllib.request
def call(base, tok, method, path, body=None):
    req = urllib.request.Request(base + "/v1/" + path, method=method, headers={"X-Vault-Token": tok},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r: return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code == 404: return {}
        raise
src, dst = ("http://127.0.0.1:334", os.environ["SRC_TOKEN"]), ("http://127.0.0.1:18299", "citoken")
n = 0
def walk(p):
    global n
    for k in (call(*src, "LIST", "secret/metadata/" + p).get("data") or {}).get("keys", []):
        if k.endswith("/"): walk(p + k); continue
        data = call(*src, "GET", "secret/data/" + p + k)["data"]["data"]
        call(*dst, "POST", "secret/data/" + p + k, {"data": data}); n += 1
walk("")
call(*dst, "POST", "secret/data/ci/marker", {"data": {"hello": "from-docker"}})
# A fresh snap derives its key from SECRET_KEY; a Docker Mini usually keeps one in Vault.
if not (call(*dst, "GET", "secret/data/orcastra/encryption-key").get("data")):
    import base64
    call(*dst, "POST", "secret/data/orcastra/encryption-key",
         {"data": {"key": base64.urlsafe_b64encode(os.urandom(32)).decode()}}); n += 1
print("stand-in Vault holds", n + 1, "secrets")
PY
before="$(key_hash http://127.0.0.1:18299 citoken)"
echo "encryption key (sha256) in the Docker Vault: ${before:0:12}"; test "$before" != none

echo "--- export from the stand-in Docker install"
sudo python3 "$GITHUB_WORKSPACE/snap/migrate/orcastra-export-docker.py" --compose-dir /tmp/fake --out /tmp/export.tar.gz
sudo tar -tzf /tmp/export.tar.gz

echo "--- fresh snap"
sudo snap remove --purge orcastra
# Another user of the host asks OpenBao for its key all through the first start.
echo 'while :; do curl -s -o /dev/null --max-time 2 -w "%{http_code}\n" -d "{\"secret_shares\":1,\"secret_threshold\":1}" http://127.0.0.1:334/v1/sys/init; sleep 0.02; done' >/tmp/ask.sh
sudo -u nobody bash /tmp/ask.sh >/tmp/asked 2>/dev/null & asking=$!
sudo snap install --dangerous "$SNAPFILE"
for i in $(seq 1 120); do curl -fsSk -o /dev/null --max-time 3 https://127.0.0.1:6969/healthz && break; sleep 3; done
for i in $(seq 1 60); do sudo test -s "$C/secrets/openbao-init.json" && break; sleep 2; done
code=$(curl -sk -o /dev/null -w '%{http_code}' -X POST https://127.0.0.1:6969/api/v1/auth/cert-login --cert /tmp/admin.pem)
sudo pkill -u nobody -f /tmp/ask.sh; wait "$asking" 2>/dev/null || true
echo "another user asked OpenBao for its key: $(sort /tmp/asked | uniq -c | xargs)"
grep -q 400 /tmp/asked && ! grep -q 200 /tmp/asked && echo "and never got it"
echo "old Administrator on the fresh snap before import: HTTP $code (expected 403)"
test "$code" = 403

echo "--- import"
sudo mkdir -p "$C/import" && sudo cp /tmp/export.tar.gz "$C/import/"
sudo head -c 200000 /tmp/export.tar.gz | sudo tee "$C/import/half.tar.gz" >/dev/null
said="$(sudo orcastra import-docker "$C/import/half.tar.gz" 2>&1)" && { echo "half a bundle was taken"; exit 1; }
grep -q 'Nothing was changed' <<<"$said" && curl -fsSk -o /dev/null https://127.0.0.1:6969/healthz && echo "half a bundle changes nothing"
mkdir -p /tmp/odd && sudo tar -xzf /tmp/export.tar.gz -C /tmp/odd && sudo ln -s ../orcastra.env /tmp/odd/config/link
sudo tar -czf "$C/import/link.tar.gz" -C /tmp/odd . && sudo rm -rf /tmp/odd
said="$(sudo orcastra import-docker "$C/import/link.tar.gz" 2>&1)" && { echo "a link was taken"; exit 1; }
grep -q 'is not a file or a folder' <<<"$said" && grep -q 'Nothing was changed' <<<"$said" && echo "a bundle with a link changes nothing"
# The operator's connection drops while it runs.
sudo python3 "$GITHUB_WORKSPACE/.github/snap-ci/hangup.py" 'goes on when the connection drops' orcastra import-docker "$C/import/export.tar.gz" \
  || { echo "--- import.log"; sudo cat "$C/run/import.log"; exit 1; }
sudo grep -q 'Import finished' "$C/run/import.log" && echo "the import finished without its terminal"
for i in $(seq 1 120); do curl -fsSk -o /dev/null --max-time 3 https://127.0.0.1:6969/healthz && break; sleep 3; done
for i in $(seq 1 60); do curl -fsS -o /dev/null --max-time 3 http://127.0.0.1:336/health && break; sleep 3; done
sudo orcastra status

code=$(curl -sk -o /tmp/login -w '%{http_code}' -X POST https://127.0.0.1:6969/api/v1/auth/cert-login --cert /tmp/admin.pem)
echo "old Administrator after import: HTTP $code"; test "$code" = 200
tok2="$(root_token)"; echo "::add-mask::$tok2"
after="$(key_hash http://127.0.0.1:334 "$tok2")"
echo "encryption key (sha256) after: ${after:0:12}"; test "$before" = "$after"
curl -fsS -H "X-Vault-Token: $tok2" http://127.0.0.1:334/v1/secret/data/ci/marker | grep -q from-docker && echo "marker secret moved"
sudo cmp config/backend/node_metadata.json "$C/config/node_metadata.json"
sudo cmp config/backend/deep/note.txt "$C/config/deep/note.txt"
sudo cmp uploads/iso/ci.iso "$C/uploads/iso/ci.iso" && echo "files moved"
sudo grep -q "^AUTHENTIK_CLIENT_ID=ci-marker" "$C/orcastra.env" && echo "settings moved"
! sudo grep -q '^BOOTSTRAP_ADMIN_TOKEN=.\+' "$C/orcastra.env" && echo "bootstrap window closed"
out=$(sudo orcastra import-docker "$C/import/export.tar.gz" 2>&1) && { echo "a second import must need --force"; exit 1; }
echo "second import refused without --force"
