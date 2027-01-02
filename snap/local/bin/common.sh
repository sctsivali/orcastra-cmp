# Shared by every Orcastra snap launcher and hook. Sourced, never executed.
# shellcheck shell=bash

set -euo pipefail

D="$SNAP_COMMON"
ENV_FILE="$D/orcastra.env"
SECRETS_DIR="$D/secrets"
RUN_DIR="$D/run"

# Loopback ports of the services that run as root: internal.py says why these.
BAO_PORT=334
BAO_CLUSTER_PORT=335
BACKEND_PORT=336
FRONTEND_PORT=337
# PostgreSQL and Redis run as snap_daemon and listen on sockets only, in a folder that nobody but root
# and they themselves can enter. The port is part of the name of PostgreSQL's socket.
SOCKETS="$RUN_DIR/sock"
PG_PORT=54329
PG_SOCKET="$SOCKETS/.s.PGSQL.$PG_PORT"
REDIS_SOCKET="$SOCKETS/redis.sock"
# There while `import-docker` replaces data. When it stays, the keys and the database do not belong together.
HALF_IMPORT="$D/.import-half"

PG_BIN="$SNAP/usr/lib/postgresql/17/bin"
PYTHON="$SNAP/bin/python3"
export PYTHONDONTWRITEBYTECODE=1

log() { echo "[orcastra:${ORCASTRA_UNIT:-cli}] $*" >&2; }

# Run a command as the unprivileged snap_daemon user (PostgreSQL refuses root).
as_daemon() {
  "$SNAP/usr/bin/setpriv" --clear-groups --reuid snap_daemon --regid snap_daemon -- "$@"
}

# A folder of PostgreSQL or Redis. Handed over once: root in the snap may not change another user's.
daemon_folder() {
  [ -d "$1" ] || mkdir -m 700 "$1"
  [ "$(stat -c %U "$1")" = snap_daemon ] || chown snap_daemon:snap_daemon "$1"
}

socket_folder() {
  # Both services start at the same time, and either may be the one that makes it.
  [ -d "$SOCKETS" ] || mkdir -m 710 "$SOCKETS" 2>/dev/null || [ -d "$SOCKETS" ]
  chown snap_daemon:root "$SOCKETS"
}

random_secret() { "$SNAP/usr/bin/openssl" rand -hex 32; }

# --- settings file -------------------------------------------------------------------------------

# Every service starts at once and several write this file; bao_bootstrap.py takes the same lock.
locked_env() (
  exec 9>"$D/.env.lock"
  "$SNAP/usr/bin/flock" -w 30 9
  "$@"
)

# The value travels in the environment: a command line is visible to every user of the host.
write_env_value() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp "$D/.env.XXXXXX")"
  chmod 600 "$tmp"
  if grep -q "^${key}=" "$ENV_FILE"; then
    V="$value" awk -v k="$key" 'BEGIN{FS=OFS="="} $1==k{print k"="ENVIRON["V"]; next} {print}' "$ENV_FILE" >"$tmp"
  else
    cat "$ENV_FILE" >"$tmp"
    printf '%s=%s\n' "$key" "$value" >>"$tmp"
  fi
  mv "$tmp" "$ENV_FILE"
}

# Replace KEY=... in the env file atomically (value may be empty).
set_env_value() { locked_env write_env_value "$1" "$2"; }

# Data without a Redis password is of version 1.0.0, whose internal services every user of the host could
# reach. The cache they could write to goes, and the secret nginx proves itself with is replaced. The password
# comes last: Redis waits for it, and a service that finds it has the new secret as well.
leave_1_0_0() {
  ! grep -q '^REDIS_PASSWORD=.' "$ENV_FILE" || return 0
  as_daemon /bin/rm -f "$D/redis/dump.rdb"
  write_env_value AUTH_PROXY_SECRET "$(random_secret)"
  write_env_value REDIS_PASSWORD "$(random_secret)"
}

# The other settings need no entry: the launchers give each one its default, so an older install gets a
# new setting with the version that brings it.
ensure_settings() {
  [ "$(id -u)" = 0 ] && [ -f "$ENV_FILE" ] || return 0
  grep -q '^REDIS_PASSWORD=.' "$ENV_FILE" || locked_env leave_1_0_0
}

# On every update, while the services are stopped: the version before can have been 1.0.0, also for a while
# after a revert.
replace_internals() {
  as_daemon /bin/rm -f "$D/redis/dump.rdb"
  set_env_value AUTH_PROXY_SECRET "$(random_secret)"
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

# For the services that are not root: the named settings as shell variables. Not in the environment,
# which other programs of the same user may read.
pick_env() {
  local name
  for name in "$@"; do
    printf -v "$name" '%s' "$(load_env && printf '%s' "${!name-}")"
    [ -n "${!name}" ] || { log "$name is missing from $ENV_FILE"; exit 1; }
  done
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
  # Host Health cannot read the mount table under confinement; measure the data disk instead.
  export ORCASTRA_HOST_DISK_PATHS="$SNAP_COMMON"
  # Nobody registers one of these as a cluster.
  export ORCASTRA_INTERNAL_PORTS="$BAO_PORT $BAO_CLUSTER_PORT $BACKEND_PORT $FRONTEND_PORT"
  export AUTH_ENABLED=true RUN_MIGRATIONS=true
  # The env file names the address version 1.0.0 listens on, and keeps it for a revert.
  if [ "$DATABASE_URL" = "postgresql+asyncpg://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:$PG_PORT/$POSTGRES_DB" ]; then
    DATABASE_URL="postgresql+asyncpg://$POSTGRES_USER:$POSTGRES_PASSWORD@/$POSTGRES_DB?host=$SOCKETS&port=$PG_PORT"
  fi
  export DATABASE_URL
  export VAULT_ENABLED=true VAULT_ADDR="http://127.0.0.1:$BAO_PORT" VAULT_UNSEAL_UI_ENABLED=true
  export REDIS_ENABLED=true REDIS_URL="unix://:$REDIS_PASSWORD@$REDIS_SOCKET?db=0"
  export WEB_CONCURRENCY="${WEB_CONCURRENCY:-2}"
  # nginx comes from another loopback address (proxy_bind in nginx.conf.in).
  export ALLOW_PRIVATE_FORWARDED_IPS=true FRONTEND_PROXY_HOSTS=127.0.0.1
  export ORCASTRA_DOMAIN="${ORCASTRA_DOMAIN:-orcastra.io}"
  export PYTHONPATH="$SNAP/backend" PYTHONUNBUFFERED=1
}

# Something listens at $1: a port on loopback, or the path of a socket. Python connects to the socket,
# because a file of that name also stays behind when its service is killed.
listens() {
  case "$1" in
    /*) "$PYTHON" -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(sys.argv[1])' "$1" 2>/dev/null ;;
    *) (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null ;;
  esac
}

wait_closed() {
  for _ in $(seq 1 "${2:-60}"); do
    listens "$1" || return 0
    sleep 1
  done
  return 1
}

wait_open() {
  for _ in $(seq 1 "${2:-120}"); do
    ! listens "$1" || return 0
    sleep 1
  done
  return 1
}

# From here on a connection that drops stops nothing. What a lost session started gets a signal, and
# every line written to a terminal that is gone fails: the signals are ignored, also by what runs from
# here, and tee goes on without the terminal. The lines are in $1 too.
carry_on() {
  trap '' HUP INT TERM
  (umask 077; : >"$1")
  exec > >(exec /usr/bin/tee -p "$1") 2>&1
  CARRY_ON=$!
}

# snapd refuses while it is busy with another change of this snap, so a request that fails is made again.
ask_snapd() {
  local try
  for try in 1 2 3 4 5; do
    snapctl "$@" && return 0
    [ "$try" = 5 ] || sleep 1
  done
  return 1
}

# Everything said is on the screen before the prompt is.
carried_on() {
  exec >&- 2>&-
  wait "$CARRY_ON" || true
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

# What the services are about to start with. A value nginx could not start with, which 1.0.0 stored, goes
# back to its default: refusing it here would undo the install or the update.
keep_settings() {
  local host port console
  IFS='|' read -r host port console <<<"$("$PYTHON" "$SNAP/bin/snap_settings.py" clean \
    "$(setting host)" "$(setting https-port)" "$(setting console-host)")"
  [ "$host" = "$(setting host)" ] || snapctl unset host
  [ "$console" = "$(setting console-host)" ] || snapctl unset console-host
  [ "$port" = "$(setting https-port)" ] || snapctl set https-port="$port"
  settings_line "$host" "$port" "$console" >"$SETTINGS_FILE"
}

if [ "$(id -u)" = 0 ]; then
  mkdir -p "$RUN_DIR" "$SECRETS_DIR"
  chmod 755 "$RUN_DIR"
  chmod 700 "$SECRETS_DIR"
fi
