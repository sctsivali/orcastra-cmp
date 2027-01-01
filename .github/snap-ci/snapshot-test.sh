#!/bin/bash
# `snap save` and `snap restore`, in the order the README gives and in the one that used to lose the
# database: right after an install, with the services running (B4). Needs the world of world.py.
# usage: snapshot-test.sh SNAPFILE   (root; the snap is installed, seeded and up)
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/lib.sh"
file="$1"
up
# A certificate for an address the host no longer has is made again, which is not what is tested here.
is "the dashboard is on this host's address" "$(orcastra.url)" "$(sed 's/^[0-9]* //' "$C/run/nginx.state")"
python3 "$here/world.py" record
snap stop orcastra >/dev/null 2>&1
id="$(snap save orcastra | tail -1 | awk '{print $1}')"
snap start orcastra
fresh() { snap remove --purge orcastra >/dev/null 2>&1; is "nothing is left in shared memory (B11)" "" "$(ls -d /dev/shm/snap.orcastra.* 2>/dev/null)"; snap install --dangerous "$file" || { fail "a new install"; finish; }; }

for moment in 0 2 8; do
  echo "== install, wait $moment s, restore, with everything running"
  fresh
  within 30 test -d "$C/postgres/17" -o -d "$C/postgres/.new" || true
  sleep "$moment"
  snap restore "$id"
  # The watchdog sees the replaced folder and starts every service on it.
  sleep 45; up
  python3 "$here/world.py" check && pass "restored" || fail "restored, $moment s after the install"
done
echo "== stop, restore, start"
fresh; up
snap stop orcastra >/dev/null 2>&1; snap restore "$id"; snap start orcastra; up
python3 "$here/world.py" check && pass "restored" || fail "restored in the documented order"
echo "== restore, then install, as on a new server"
snap remove --purge orcastra >/dev/null 2>&1
snap restore "$id"; snap install --dangerous "$file" || { fail "a new install"; finish; }; up
python3 "$here/world.py" check && pass "restored" || fail "restored before the install"
snap forget "$id" >/dev/null
finish
