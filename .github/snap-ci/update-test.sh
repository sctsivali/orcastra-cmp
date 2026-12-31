#!/bin/bash
# The update from the version the store serves to this build (A5), an update that cannot be backed up,
# one whose migration fails, and the ways back (A6). Needs the world of world.py in the old version.
# usage: update-test.sh NEW.snap   (root; the store's version is installed, seeded and up)
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/lib.sh"
new="$1"
revision() { readlink /snap/orcastra/current; }
version() { snap list orcastra | awk 'NR==2{print $2}'; }
world() { python3 "$here/world.py" "$@"; }
kept() { world check && pass "$1" || fail "$1"; }
update() { snap install --dangerous "$new" >/dev/null; }
schema() { db -Atc "$1"; }
up; old="$(version)"; old_revision="$(revision)"; echo "the store serves $old (revision $old_revision)"
world record

echo "== no room for the backup: the update does not happen"
room="$(($(stat -c %s "$new") / 1048576 + 200))"
free="$(df --output=avail -B1M "$C" | tail -1 | tr -d ' ')"
fallocate -l "$((free - room))M" /var/snap/orcastra-ci-filler
said="$(update 2>&1)"; code=$?
rm -f /var/snap/orcastra-ci-filler
is "snapd refuses it" 1 "$code"
has "it says why" 'could not be backed up' "$said"
is "the old version is still the one" "$old" "$(version)"
kept "with all its data"

echo "== another program holds a port this version needs: the update does not happen"
python3 -m http.server 336 --bind 127.0.0.1 >/dev/null 2>&1 & holder=$!
sleep 1
said="$(update 2>&1)"; code=$?
kill "$holder"; wait "$holder" 2>/dev/null
is "snapd refuses it" 1 "$code"
has "it says why" 'port 336 is used by another program' "$said"
is "the old version is still the one" "$old" "$(version)"
kept "with all its data"

echo "== another program has the IPv6 side of the dashboard's port, which 1.0.0 leaves free"
if [ -e /proc/net/if_inet6 ]; then
  python3 -m http.server 6969 --bind ::1 >/dev/null 2>&1 & holder=$!
  sleep 1
  said="$(update 2>&1)"; code=$?
  kill "$holder"; wait "$holder" 2>/dev/null
  is "snapd refuses it" 1 "$code"
  has "it says why" 'port 6969 is used by another program' "$said"
  is "the old version is still the one" "$old" "$(version)"
fi

echo "== a migration that fails"
schema 'create table cluster_access_requests (id int)' >/dev/null
update
sleep 25
has "the dashboard is down and status says so" 'backend +DOWN' "$(orcastra status 2>&1)"
orcastra restore-backup --yes; snap revert orcastra; up
is "the version from before runs" "$old" "$(version)"
schema 'drop table cluster_access_requests' >/dev/null
kept "with all its data"

echo "== the update"
# On the open port of 1.0.0, which has no password.
cache_1_0_0() { python3 -c 'import socket,sys; s=socket.create_connection(("127.0.0.1", 63799), 5); s.sendall(sys.argv[1].encode()+b"\r\n"); print(s.recv(200).decode())' "$1"; }
has "an entry in the cache of 1.0.0" 'OK' "$(cache_1_0_0 'SET ci:from-before 1')"
passed_on="$(env_value AUTH_PROXY_SECRET)"
update; up
has "it does not carry over" '^0$' "$(REDISCLI_AUTH="$(env_value REDIS_PASSWORD)" redis-cli -s "$SOCK/redis.sock" exists ci:from-before)"
[ "$(env_value AUTH_PROXY_SECRET)" != "$passed_on" ] && pass "nor does the secret between its services" || fail "nor does the secret between its services"
[ -e "$C/openbao/.initialised" ] && pass "its OpenBao is known as its own" || fail "its OpenBao is known as its own"
[ "$(version)" != "$old" ] && pass "a new version runs" || fail "a new version runs"
kept "with all its data"
[ "$(env_value REDIS_PASSWORD | wc -c)" -ge 32 ] && pass "a setting 1.0.0 did not have is there" || fail "a setting 1.0.0 did not have is there"
has "the dashboard names the new version" "$(version | cut -d+ -f1)" "$(cd "$here" && python3 -c 'import world; print(world.call("admin", "GET", "/system/version"))')"
has "a backup of the old data is kept" "data of ${old%%+*} " "$(orcastra backups)"
is "closed to others" 700 "$(stat -c %a "$C/backups")"

echo "== the way back, by an operator whose connection drops while it runs"
python3 "$here/hangup.py" 'goes on when the connection drops' orcastra restore-backup --yes; is "restore-backup finishes" 0 $?
has "what it said is kept" 'sudo snap revert orcastra' "$(cat "$C/run/restore.log")"
snap revert orcastra; up
is "the version from before runs" "$old" "$(version)"
kept "with the data from before the update"

echo "== somebody reverts first"
update; up; snap revert orcastra; sleep 20
has "the old version cannot read the new database" 'backend +DOWN' "$(orcastra status 2>&1)"
update; up
orcastra restore-backup --yes; snap revert orcastra; up
is "the version from before runs" "$old" "$(version)"
kept "with the data from before the update"

echo "== and forward again, to stay"
update; up; kept "with all its data"

echo "== what an Administrator revoked by the old version left working"
key() { (cd "$here" && python3 -c 'import world; print(world.leaver_key())'); }
is "the update ends nothing by itself" 200 "$(key)"
has "status names it" '1 API key of 1 revoked operator still works' "$(orcastra status)"
listed="$(orcastra revoked-access)"
has "the list says whose" 'leaver@.*revoked' "$listed"; has "and which" 'leaver-key' "$listed"
orcastra revoked-access --end-all; is "ending it" 0 $?
for _ in $(seq 1 40); do [ "$(key)" = 401 ] && break; sleep 3; done
is "the key is refused" 401 "$(key)"
hasnot "status is quiet again" 'revoked operator' "$(orcastra status)"
has "nothing is listed" 'Nothing is left' "$(orcastra revoked-access)"
kept "with everything of the others"
finish
