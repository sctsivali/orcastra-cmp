# Shared by every Orcastra snap launcher and hook. Sourced, never executed.
# shellcheck shell=bash

set -euo pipefail

D="$SNAP_COMMON"
ENV_FILE="$D/orcastra.env"
SECRETS_DIR="$D/secrets"
RUN_DIR="$D/run"

# Loopback ports. Picked away from the usual defaults so a host already running PostgreSQL,
# Redis or Vault keeps them. snap_settings.py refuses them for https-port.
PG_PORT=54329
REDIS_PORT=63799
BAO_PORT=18200
BAO_CLUSTER_PORT=18201
BACKEND_PORT=14050
FRONTEND_PORT=12025

PG_BIN="$SNAP/usr/lib/postgresql/17/bin"
PYTHON="$SNAP/bin/python3"
export PYTHONDONTWRITEBYTECODE=1

log() { echo "[orcastra:${ORCASTRA_UNIT:-cli}] $*" >&2; }

# Run a command as the unprivileged snap_daemon user (PostgreSQL refuses root).
as_daemon() {
  "$SNAP/usr/bin/setpriv" --clear-groups --reuid snap_daemon --regid snap_daemon -- "$@"
}

random_secret() { "$SNAP/usr/bin/openssl" rand -hex 32; }

# --- settings file -------------------------------------------------------------------------------

# Every service starts at once and several write this file; bao_bootstrap.py takes the same lock.
locked_env() (
  exec 9>"$D/.env.lock"
  "$SNAP/usr/bin/flock" -w 30 9
  "$@"
)

write_env_value() {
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

add_env_value() {
  grep -q "^$1=." "$ENV_FILE" || write_env_value "$1" "$2"
}

# Replace KEY=... in the env file atomically (value may be empty).
set_env_value() { locked_env write_env_value "$1" "$2"; }

# Secrets that came after an install was made. Only a missing one is added; a value that is there is
# never changed. The other settings need no entry: the launchers give each one its default, so an
# older install gets a new setting with the version that brings it.
ensure_settings() {
  [ "$(id -u)" = 0 ] && [ -f "$ENV_FILE" ] || return 0
  if ! grep -q '^REDIS_PASSWORD=.' "$ENV_FILE"; then
    locked_env add_env_value REDIS_PASSWORD "$(random_secret)"
  fi
}

load_env() {
  if [ ! -f "$ENV_FILE" ]; then
    log "missing $ENV_FILE (the install hook writes it)"
    exit 1
  fi
  ensure_settings
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  # The file of an updated install still names the version it was made with.
  APP_VERSION="${SNAP_VERSION%%+*}"
  set +a
}

# --- addresses -----------------------------------------------------------------------------------

setting() { snapctl get "$1" 2>/dev/null || true; }

https_port() {
  local port
  port="$(setting https-port)"
  echo "${port:-6969}"
}

public_url() { "$PYTHON" "$SNAP/bin/address.py" url; }

# ADDRESS, and the URLs made of it for everything that carries them.
find_address() {
  local url console port
  read -r ADDRESS url < <("$PYTHON" "$SNAP/bin/address.py" show "$@")
  console="$(setting console-host)"
  port="$(https_port)"
  if [ -n "$console" ]; then
    console="https://$console"
    [ "$port" = 443 ] || console="$console:$port"
  fi
  export NEXTAUTH_URL="$url" NEXT_PUBLIC_API_URL="$url" PUBLIC_API_BASE_URL="$url"
  # Where a console link opens, by the rule of docker-compose.mini.yml.
  export PUBLIC_DASHBOARD_URL="${console:-${PUBLIC_DASHBOARD_URL:-$url}}"
  export CORS_ORIGINS="${CORS_ORIGINS_EXTRA:+$CORS_ORIGINS_EXTRA,}$url"
}

# For a service: the address stays the same until the watchdog restarts it for another one.
export_urls() {
  find_address --save
  started_with "$NEXTAUTH_URL"
}

# For the watchdog: the data folder and the address this service started with.
started_with() {
  printf '%s %s\n' "$(stat -c %i "$D")" "$1" >"$RUN_DIR/$ORCASTRA_UNIT.state"
}

# What the backend and the host commands of the same code run with. Needs load_env.
backend_env() {
  export ORCASTRA_EDITION=mini
  export ORCASTRA_CONFIG_DIR="$D/config"
  export IMAGE_UPLOAD_DIR="$D/uploads" ISO_UPLOAD_DIR="$D/uploads"
  export TMPDIR="$D/tmp"
  # TLS client keys for LXD nodes stay in memory, as with the Docker tmpfs. Snap confinement
  # allows /dev/shm only under snap.<name>.*.
  export ORCASTRA_LXD_CERT_DIR="/dev/shm/snap.$SNAP_INSTANCE_NAME.lxd-certs"
  # Host Health cannot read the mount table under confinement; measure the data disk instead.
  export ORCASTRA_HOST_DISK_PATHS="$SNAP_COMMON"
  # Nobody registers one of these as a cluster.
  export ORCASTRA_INTERNAL_PORTS="$PG_PORT $REDIS_PORT $BAO_PORT $BAO_CLUSTER_PORT $BACKEND_PORT $FRONTEND_PORT"
  export AUTH_ENABLED=true RUN_MIGRATIONS=true
  export VAULT_ENABLED=true VAULT_ADDR="http://127.0.0.1:$BAO_PORT" VAULT_UNSEAL_UI_ENABLED=true
  export REDIS_ENABLED=true REDIS_URL="redis://:$REDIS_PASSWORD@127.0.0.1:$REDIS_PORT/0"
  export WEB_CONCURRENCY="${WEB_CONCURRENCY:-2}"
  export ALLOW_PRIVATE_FORWARDED_IPS=true
  export ORCASTRA_DOMAIN="${ORCASTRA_DOMAIN:-orcastra.io}"
  export PYTHONPATH="$SNAP/backend" PYTHONUNBUFFERED=1
}

wait_closed() {
  local port="$1" tries="${2:-60}"
  for _ in $(seq 1 "$tries"); do
    if ! (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then return 0; fi
    sleep 1
  done
  return 1
}

wait_tcp() {
  local port="$1" tries="${2:-120}"
  for _ in $(seq 1 "$tries"); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then return 0; fi
    sleep 1
  done
  return 1
}

# The folders nginx needs. Its workers run as snap_daemon.
nginx_folders() {
  mkdir -p "$D/certs" "$D/nginx"/{tmp,logs}
  # The install hook runs with umask 077; the workers must pass through here.
  chmod 711 "$D/nginx"
  # nginx opens its logs as root, before its workers give that up.
  chmod 700 "$D/nginx/logs"
  [ "$(stat -c %U "$D/nginx/tmp")" = snap_daemon ] || chown snap_daemon:snap_daemon "$D/nginx/tmp"
  # Root in the snap has no DAC override on snap_daemon's directories, so the temp
  # subdirectories nginx wants must already exist, created by their owner.
  local sub
  for sub in body proxy fastcgi uwsgi scgi; do
    [ -d "$D/nginx/tmp/$sub" ] || as_daemon /bin/mkdir -m 700 "$D/nginx/tmp/$sub"
  done
}

nginx_test() { "$SNAP/usr/sbin/nginx" -t -q -p "$D/nginx" -c "$1" -e stderr; }

# The settings the services run with, so the configure hook can tell a change from a repeat.
settings_line() { printf '%s|%s|%s' "$1" "$2" "$3"; }
SETTINGS_FILE="$D/.settings"

if [ "$(id -u)" = 0 ]; then
  mkdir -p "$RUN_DIR" "$SECRETS_DIR"
  chmod 755 "$RUN_DIR"
  chmod 700 "$SECRETS_DIR"
fi
