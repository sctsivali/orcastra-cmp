# Shared by every Orcastra snap launcher. Sourced, never executed.
# shellcheck shell=bash

set -euo pipefail

D="$SNAP_COMMON"
ENV_FILE="$D/orcastra.env"
SECRETS_DIR="$D/secrets"
RUN_DIR="$D/run"

# Loopback ports. Picked away from the usual defaults so a host already running PostgreSQL,
# Redis or Vault keeps them.
PG_PORT=54329
REDIS_PORT=63799
BAO_PORT=18200
BAO_CLUSTER_PORT=18201
BACKEND_PORT=14050
FRONTEND_PORT=12025

PG_BIN="$SNAP/usr/lib/postgresql/17/bin"

log() { echo "[orcastra:${ORCASTRA_UNIT:-cli}] $*" >&2; }

# Run a command as the unprivileged snap_daemon user (PostgreSQL refuses root).
as_daemon() {
  "$SNAP/usr/bin/setpriv" --clear-groups --reuid snap_daemon --regid snap_daemon -- "$@"
}

load_env() {
  if [ ! -f "$ENV_FILE" ]; then
    log "missing $ENV_FILE (the install hook writes it)"
    exit 1
  fi
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
}

# Replace KEY=... in the env file atomically (value may be empty).
set_env_value() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp "$D/.env.XXXXXX")"
  chmod 600 "$tmp"
  if grep -q "^${key}=" "$ENV_FILE"; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$ENV_FILE" >"$tmp"
  else
    cat "$ENV_FILE" >"$tmp"
    printf '%s=%s\n' "$key" "$value" >>"$tmp"
  fi
  mv "$tmp" "$ENV_FILE"
}

# The address operators open. `snap set orcastra host=...` wins; otherwise the address of the
# default route, falling back to 127.0.0.1.
detect_host() {
  local h
  h="$(snapctl get host 2>/dev/null || true)"
  if [ -z "$h" ]; then
    h="$("$SNAP/bin/python3" -c 'import socket
s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])
except OSError:
    print("127.0.0.1")' 2>/dev/null || echo 127.0.0.1)"
  fi
  echo "$h"
}

https_port() {
  local p
  p="$(snapctl get https-port 2>/dev/null || true)"
  echo "${p:-6969}"
}

public_url() {
  local host port
  host="$(detect_host)"
  port="$(https_port)"
  case "$host" in *:*) host="[$host]" ;; esac
  if [ "$port" = "443" ]; then echo "https://$host"; else echo "https://$host:$port"; fi
}

export_urls() {
  local url
  url="$(public_url)"
  export NEXTAUTH_URL="$url" NEXT_PUBLIC_API_URL="$url" PUBLIC_API_BASE_URL="$url"
  export CORS_ORIGINS="${CORS_ORIGINS_EXTRA:+$CORS_ORIGINS_EXTRA,}$url"
}

wait_tcp() {
  local port="$1" tries="${2:-120}"
  for _ in $(seq 1 "$tries"); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then return 0; fi
    sleep 1
  done
  return 1
}

if [ "$(id -u)" = 0 ]; then
  mkdir -p "$RUN_DIR" "$SECRETS_DIR"
  chmod 700 "$SECRETS_DIR"
fi
