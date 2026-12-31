# Shared by the snap tests. Sourced as root, on a host where the snap may be installed and removed.
# shellcheck shell=bash
set -uo pipefail
C=/var/snap/orcastra/common
FAILED=0
pass() { echo "  PASS  $1"; }
fail() { echo "  FAIL  $1${2:+  ($2)}"; FAILED=$((FAILED + 1)); }
# is WHAT WANTED GOT
is() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1" "wanted '$2', got '$3'"; fi; }
# has WHAT PATTERN TEXT
has() { if grep -qiE -- "$2" <<<"$3"; then pass "$1"; else fail "$1" "no '$2' in: $(tail -c 300 <<<"$3" | tr '\n' ' ')"; fi; }
hasnot() { if grep -qiE -- "$2" <<<"$3"; then fail "$1" "found: $(grep -iE -- "$2" <<<"$3" | head -2 | cut -c1-200)"; else pass "$1"; fi; }
finish() { [ "$FAILED" = 0 ] && echo "all passed" || { echo "$FAILED failed"; exit 1; }; }
# within SECONDS COMMAND...
within() { local ends=$((SECONDS + $1)); shift; until "$@"; do [ "$SECONDS" -lt "$ends" ] || return 1; sleep 1; done; }
answers() { curl -fsk -o /dev/null --max-time 3 "https://127.0.0.1:${1:-6969}/api/v1/auth/cert-status"; }
all_ok() { local s; s="$(orcastra status 2>/dev/null)" && ! grep -q 'DOWN\|SEALED' <<<"$s"; }
up() { within "${2:-240}" answers "${1:-6969}" && within 60 all_ok || { fail "the dashboard comes up"; orcastra status; }; }
# Where the installed version listens: 1.0.0 on loopback ports every user of the host can use.
SOCK="$C/run/sock"
bao_url() { if ss -ltnH 'sport = :334' | grep -q .; then echo http://127.0.0.1:334; else echo http://127.0.0.1:18200; fi; }
db() { # psql arguments, as the dashboard's own database user
  local at=127.0.0.1
  [ ! -S "$SOCK/.s.PGSQL.54329" ] || at="$SOCK"
  PGPASSWORD="$(env_value POSTGRES_PASSWORD)" psql -h "$at" -p 54329 -U orcastra -d orcastra "$@"
}
env_value() { sed -n "s/^$1=//p" "$C/orcastra.env"; }
