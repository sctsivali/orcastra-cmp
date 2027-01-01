#!/bin/bash
# What the snap repairs by itself, what an operator repairs with one command, and what other users of
# the host cannot reach. Needs the world of world.py in it.
# usage: recovery-test.sh   (root; the snap is installed, seeded and up)
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/lib.sh"
WORLD="${WORLD:-/root/world}"
up
sealed() { curl -s "$(bao_url)/v1/sys/seal-status" | grep -o '"sealed":[a-z]*'; }
unsealed() { [ "$(sealed)" = '"sealed":false' ]; }
sign_in() { curl -sk -o /dev/null -w '%{http_code}' -X POST https://127.0.0.1:6969/api/v1/auth/cert-login --cert "$1"; }
as_user() { runuser -u nobody -- "$@" 2>&1; }

echo "== a sign-in in a browser is in the account's own history"
browser_sign_in() { # as the pages of NextAuth do it
  local jar url token; jar="$(mktemp)"; url="$(orcastra url)"
  local ask=(curl -sk --cert "$WORLD/admin.pem" -b "$jar" -c "$jar" -A "$1")
  token="$("${ask[@]}" "$url/api/auth/csrf" | python3 -c 'import json,sys; print(json.load(sys.stdin)["csrfToken"])')"
  "${ask[@]}" -o /dev/null --data-urlencode "csrfToken=$token" -d json=true "$url/api/auth/callback/client-cert"
  "${ask[@]}" "$url/api/auth/session"; rm -f "$jar"
}
history() { db -Atc "SELECT count(*) || ' ' || coalesce(max(user_agent), '') || ' ' || coalesce(max(client_ip), '') FROM account_sign_ins WHERE user_agent = '$1'"; }
has "the browser is signed in" '"email"' "$(browser_sign_in snap-ci-browser)"
has "one sign-in, with the browser and its address" '^1 snap-ci-browser [0-9a-f.:]+$' "$(history snap-ci-browser)"
curl -sk -o /dev/null -A snap-ci-page -X POST -H 'Content-Type: application/json' -H 'X-Orcastra-Sign-In: initial' -d '{}' \
  --cert "$WORLD/admin.pem" https://127.0.0.1:6969/api/v1/auth/cert-login
is "a page cannot add to it by itself" 0 "$(history snap-ci-page | cut -d' ' -f1)"

echo "== OpenBao is killed (B5)"
pkill -9 -f 'bin/bao server'; sleep 2
within 90 unsealed && pass "unsealed again by itself" || fail "unsealed again by itself" "$(sealed)"
within 60 all_ok && pass "everything is up" || fail "everything is up"
echo "== with the key moved off the host it stays sealed"
mv "$C/secrets/openbao-init.json" /root/kept-init.json
pkill -9 -f 'bin/bao server'; sleep 40
is "it stays sealed" '"sealed":true' "$(sealed)"
has "status says so" 'openbao +SEALED' "$(orcastra status 2>&1)"
is "the log says it once" 1 "$(journalctl -u snap.orcastra.watchdog --since -60s --no-pager -o cat | grep -c 'is sealed')"
mv /root/kept-init.json "$C/secrets/openbao-init.json"
within 60 unsealed && pass "and opens when the key is back" || fail "and opens when the key is back"

echo "== a store that is not this snap's own"
rm "$C/openbao/data/.ours"; mv "$C/secrets/openbao-init.json" /root/kept-init.json
token="$(env_value VAULT_TOKEN)"; sed -i 's/^VAULT_TOKEN=.*/VAULT_TOKEN=/' "$C/orcastra.env"
snap restart orcastra.openbao; within 60 test -n "$(sealed)"
has "status says so" 'openbao +NOT SET UP' "$(orcastra status 2>&1)"
[ ! -e "$C/openbao/data/.ours" ] && pass "and it is looked at again at the next start" || fail "and it is looked at again at the next start"
sed -i "s/^VAULT_TOKEN=.*/VAULT_TOKEN=$token/" "$C/orcastra.env"; mv /root/kept-init.json "$C/secrets/openbao-init.json"
snap restart orcastra.openbao; within 90 unsealed; up
hasnot "with the key back it is its own" 'NOT SET UP' "$(orcastra status 2>&1)"
echo "== an import that stopped half way (a reboot, a power cut)"
touch "$C/.import-half"; snap restart orcastra.backend; sleep 5
has "status says so" 'import +STOPPED HALF WAY' "$(orcastra status 2>&1)"
has "and the backend does not use keys and a database that do not belong together" 'backend +DOWN' "$(orcastra status 2>&1)"
rm "$C/.import-half"; snap restart orcastra.backend; up

echo "== the database and Redis are for the dashboard only (B7)"
redis() { redis-cli -s "$SOCK/redis.sock" "$@" 2>&1; }
password="$(env_value REDIS_PASSWORD)"
[ "${#password}" -ge 32 ] && pass "Redis has a password" || fail "Redis has a password" "${#password} characters"
has "without it not even root reads" 'NOAUTH' "$(redis keys '*')"
has "another user does not reach Redis" 'denied' "$(as_user redis-cli -s "$SOCK/redis.sock" ping)"
has "nor PostgreSQL" 'denied' "$(as_user psql -h "$SOCK" -p 54329 -U orcastra -d orcastra -c 'select 1')"
is "the dashboard uses it" yes "$([ "$(REDISCLI_AUTH="$password" redis client list | grep -c 'addr')" -gt 1 ] && echo yes)"
hasnot "no process shows it" "$password" "$(as_user ps -eo args)"
has "its file is closed to others" 'denied' "$(as_user cat "$C/run/redis.conf")"
hasnot "it is not in a log" "$password" "$(journalctl -u 'snap.orcastra.*' --no-pager -o cat)"
for name in postgres redis-server nginx; do
  given="$(tr '\0' '\n' <"/proc/$(pgrep -o -u snap_daemon -x "$name")/environ" | cut -d= -f2-)"
  [ -n "$given" ] && is "$name was given no secret" 0 \
    "$(grep -E '^(SECRET_KEY|LOCAL_JWT_SECRET|NEXTAUTH_SECRET|AUTH_PROXY_SECRET|VAULT_TOKEN|POSTGRES_PASSWORD|REDIS_PASSWORD)=.' "$C/orcastra.env" | cut -d= -f2- | grep -cFxf - <(echo "$given"))"
done
echo "== nobody else can listen where a service of the snap does"
for port in 334 335 336 337; do
  has "port $port" 'Permission denied' "$(as_user python3 -c "import socket; socket.socket().bind(('127.0.0.1', $port))")"
done
is "the snap listens nowhere else but on the https port" "334 335 336 337 6969" \
  "$(ss -ltnpH | grep -E '"(postgres|redis-server|bao|python3|node|next-server[^"]*|nginx)"' | awk '{print $4}' | sed 's/.*://' | sort -nu | xargs)"
for side in 0.0.0.0 ::; do
  has "nor on the dashboard's port, at $side" 'Address already in use' \
    "$(as_user python3 -c "import socket; socket.socket(socket.AF_INET6 if ':' in '$side' else socket.AF_INET).bind(('$side', 6969))")"
done
is "which answers on IPv6 too" 200 "$(curl -gsk -o /dev/null -w '%{http_code}' 'https://[::1]:6969/healthz')"
if [ -e /proc/net/if_inet6 ]; then
  snap stop orcastra.nginx >/dev/null; as_user timeout 90 python3 -m http.server 6969 --bind ::1 >/dev/null & sleep 2
  snap start orcastra.nginx; up
  has "somebody who took the IPv6 side meanwhile is named" 'ipv6 +ANOTHER PROGRAM' "$(orcastra status 2>&1)"
  pkill -u nobody -f 'http.server 6969'; sleep 1; snap restart orcastra.nginx; up
  hasnot "and gone after a restart of nginx" 'ipv6 +ANOTHER' "$(orcastra status 2>&1)"
fi
limit="$(sysctl -n net.ipv4.ip_unprivileged_port_start)"
hasnot "status has nothing to say about it" 'ports +OPEN' "$(orcastra status 2>&1)"
sysctl -qw net.ipv4.ip_unprivileged_port_start=80
has "until the host lets everybody listen there" 'ports +OPEN' "$(orcastra status 2>&1)"
sysctl -qw net.ipv4.ip_unprivileged_port_start="$limit"
echo "== the client keys in memory"
shm=/dev/shm/snap.orcastra.lxd-certs
as_user mkdir "$shm"; as_user touch "$shm/theirs"
snap restart orcastra.backend; sleep 3; up
folder="$(tr '\0' '\n' <"/proc/$(pgrep -of 'uvicorn app.main:app')/environ" | sed -n 's/^ORCASTRA_LXD_CERT_DIR=//p')"
has "a folder with a name of its own" "^$shm\\.[A-Za-z0-9]{10}$" "$folder"
is "closed to others" "root 700" "$(stat -c '%U %a' "$folder")"
is "the one from before is gone" 1 "$(find /dev/shm -maxdepth 1 -name 'snap.orcastra.lxd-certs.*' | wc -l)"
is "a folder somebody else made is not used" theirs "$(ls "$shm")"
as_user rm -r "$shm"
echo "== other users of the host"
for file in orcastra.env secrets/openbao-init.json nginx/conf/nginx.conf nginx/conf/dashboard.conf certs/server.key backups .settings config nginx/logs/access.log; do
  [ ! -e "$C/$file" ] || has "$file is closed to them" 'denied' "$(as_user ls "$C/$file/." "$C/$file"; as_user cat "$C/$file")"
done

echo "== the access log is bounded (B6)"
head -c 60M /dev/zero | tr '\0' 'x' >>"$C/nginx/logs/access.log"
within 40 test "$(stat -c %s "$C/nginx/logs/access.log")" -lt 1000000 || true
sleep 1; size="$(stat -c %s "$C/nginx/logs/access.log")"
[ "$size" -lt 5000000 ] && pass "cut" || fail "cut" "$size bytes"
curl -sk -o /dev/null https://127.0.0.1:6969/healthz?after-the-cut; sleep 1
has "nginx writes on in it" 'after-the-cut' "$(cat "$C/nginx/logs/access.log")"
is "one older file of 50 MB" 52428800 "$(stat -c %s "$C/nginx/logs/access.log.1")"

echo "== the operator's command (B3, B8, B9, B11)"
is "an unknown service is refused" 1 "$(orcastra logs nginxx >/dev/null 2>&1; echo $?)"
is "a known one is not" 0 "$(orcastra logs nginx >/dev/null 2>&1; echo $?)"
hasnot "orcastra.url is not loopback" '127\.0\.0\.1' "$(orcastra.url)"
hasnot "status prints no curl errors" 'curl:' "$(snap stop orcastra.frontend >/dev/null 2>&1; orcastra status 2>&1; snap start orcastra.frontend)"
up
has "recover-admin wants an address" 'Usage' "$(orcastra recover-admin 2>&1)"
has "and leaves working Administrators alone" 'can still sign in' "$(orcastra recover-admin ci-admin@example.org 2>&1)"
out="$(orcastra recover-admin new-admin@example.org --force 2>&1)"
file="$(grep -o "$C/recovered-admin-[0-9TZ]*\.p12" <<<"$out")"
[ -n "$file" ] && [ -s "$file" ] && pass "it names the file it wrote" || fail "it names the file it wrote" "$out"
hasnot "and nothing of Docker" 'config/backend|docker' "$out"
openssl pkcs12 -in "$file" -passin "pass:$(sed -n 's/^Import password (shown once): //p' <<<"$out")" -nodes -out "$WORLD/recovered.pem" 2>/dev/null
is "the new certificate signs in" 200 "$(sign_in "$WORLD/recovered.pem")"
is "the file is closed to others" 600 "$(stat -c %a "$file")"
if [ -f "$WORLD/before.json" ]; then
  has "it is in the audit log, whose chain verifies" '"valid": true' "$(cd "$here" && python3 -c 'import json,world; print(json.dumps(world.call("admin","GET","/audit-log/verify")))')"
fi

echo "== a disk that is nearly full (B11)"
free="$(df --output=avail -B1M "$C" | tail -1 | tr -d ' ')"
fallocate -l "$((free - 500))M" "$C/tmp/filler" && has "status warns" 'disk +LOW' "$(orcastra status 2>&1)"; rm -f "$C/tmp/filler"
hasnot "and stops when there is room" 'disk +LOW' "$(orcastra status 2>&1)"

echo "== pages and rules inside the snap"
python3 "$here/world.py" features; is "all of them" 0 $?

echo "== the server certificate in its last month"
served() { openssl s_client -connect 127.0.0.1:6969 </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256; }
days() { echo $((($(date -d "$(openssl s_client -connect 127.0.0.1:6969 </dev/null 2>/dev/null | openssl x509 -noout -enddate | cut -d= -f2)" +%s) - $(date +%s)) / 86400)); }
short() { # a pair that ends in ten days, read by the running nginx
  openssl req -x509 -newkey rsa:2048 -nodes -days 10 -subj /CN=old -keyout "$C/certs/server.key" -out "$C/certs/server.crt" 2>/dev/null
  kill -HUP "$(cat "$C/run/nginx.pid")"; sleep 2
}
nginx="$(cat "$C/run/nginx.pid")"
short; is "nginx serves the old one" 9 "$(days)"
snap restart orcastra.watchdog
ends=$((SECONDS + 60)); while [ "$(days)" -lt 800 ] && [ "$SECONDS" -lt "$ends" ]; do sleep 1; done
is "it is renewed" yes "$([ "$(days)" -ge 823 ] && echo yes || days)"
is "without a restart of nginx" "$nginx" "$(cat "$C/run/nginx.pid")"
has "for the same names" "$(cut -d' ' -f1 "$C/certs/.host" | sed 's/\./\\./g')" "$(openssl x509 -in "$C/certs/server.crt" -noout -ext subjectAltName)"
is "its key is closed to others" 600 "$(stat -c %a "$C/certs/server.key")"
touch "$C/certs/custom"; short; mine="$(served)"
snap restart orcastra.watchdog; sleep 25
is "one of the operator's own is left alone" "$mine" "$(served)"
rm "$C/certs/custom"; snap restart orcastra.nginx; up
# The backend answers one slash too many with a redirect, and a program sends its key again to where that leads.
is "a redirect of the API stays on https" "307 https://127.0.0.1:6969/api/v1/mcp" "$(curl -sk -o /dev/null -w '%{http_code} %{redirect_url}' https://127.0.0.1:6969/api/v1/mcp/)"
is "and http:// leads to https://" "307 https://127.0.0.1:6969/clusters?a=1" "$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' 'http://127.0.0.1:6969/clusters?a=1')"

echo "== pages of its own (B10)"
page() { curl -sk --max-time 5 "$@"; }
snap stop orcastra.frontend >/dev/null
has "a browser reads that it is starting" '<title>Orcastra is starting</title>' "$(page https://127.0.0.1:6969/)"
hasnot "not nginx's page" '<center>nginx' "$(page https://127.0.0.1:6969/)"
has "a program reads JSON" '^\{"detail":' "$(page https://127.0.0.1:6969/api/v1/clusters)"
is "with the status it had" 502 "$(page -o /dev/null -w '%{http_code}' https://127.0.0.1:6969/)"
snap start orcastra.frontend >/dev/null
# TLS itself accepts these; the dates are judged by nginx.
for when in "expired|20200101000000Z|20200201000000Z|has expired" "early|20990101000000Z|20990201000000Z|is not valid yet"; do
  IFS='|' read -r name from until says <<<"$when"
  dir="$(mktemp -d)"
  : >"$dir/index"; echo 01 >"$dir/serial"
  printf '[ca]\ndefault_ca=c\n[c]\nnew_certs_dir=%s\ndatabase=%s/index\nserial=%s/serial\ndefault_md=sha256\npolicy=p\n[p]\ncommonName=supplied\n' "$dir" "$dir" "$dir" >"$dir/ca.cnf"
  openssl req -new -newkey rsa:2048 -nodes -keyout "$dir/key" -subj "/CN=<b>$name" -out "$dir/csr" 2>/dev/null
  openssl ca -batch -config "$dir/ca.cnf" -selfsign -keyfile "$dir/key" -in "$dir/csr" -startdate "$from" -enddate "$until" -out "$dir/crt" >/dev/null 2>&1
  mine=(--cert "$dir/crt" --key "$dir/key")
  text="$(page "${mine[@]}" https://127.0.0.1:6969/)"
  has "certificate $name: the page says it $says" "<h1>This certificate $says" "$text"
  has "it shows the server's clock" "<dt>Server clock</dt><dd>$(date +%Y-)" "$text"
  hasnot "a name in the certificate is text, not HTML" '<b>' "$text"
  is "status 400" 400 "$(page -o /dev/null -w '%{http_code}' "${mine[@]}" https://127.0.0.1:6969/)"
  has "a program reads JSON" 'client_certificate_not_valid' "$(page "${mine[@]}" https://127.0.0.1:6969/api/v1/clusters)"
  rm -rf "$dir"
done
up
finish
