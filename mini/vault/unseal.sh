#!/bin/sh
# Orcastra Mini: keep Vault unsealed (the vault-unsealer service, compose profile auto-unseal).
#
# Every UNSEAL_INTERVAL seconds it asks Vault whether it is sealed and, if so, submits the key
# shares in UNSEAL_KEYS_FILE (one per line, `#` comments allowed) until Vault opens. A share is
# written to a file on this container's private tmpfs and posted from there, so it never appears
# on a command line, and nothing here prints a share: the log says only how far Vault got.
set -eu

ADDR="${VAULT_ADDR:-http://vault:8200}"
KEYS="${UNSEAL_KEYS_FILE:-/run/unseal-keys}"
INTERVAL="${UNSEAL_INTERVAL:-15}"
BODY=/tmp/unseal.json

log() { echo "vault-unsealer: $*"; }

sealed() {
    # 0 when Vault answers sealed, 1 when it answers unsealed, 2 when it does not answer.
    status=$(wget -q -T 5 -O - "$ADDR/v1/sys/seal-status" 2>/dev/null) || return 2
    case "$status" in
        *'"sealed":true'*) return 0 ;;
        *'"sealed":false'*) return 1 ;;
        *) return 2 ;;
    esac
}

unseal() {
    if [ ! -r "$KEYS" ]; then
        log "no readable key file at $KEYS; leaving Vault sealed"
        return 1
    fi
    submitted=0
    # Read with a here-document so the loop runs in this shell, not a subshell.
    while IFS= read -r share || [ -n "$share" ]; do
        share=$(printf '%s' "$share" | tr -d ' \t\r')
        case "$share" in ''|'#'*) continue ;; esac
        case "$share" in *[!A-Za-z0-9+/=]*) log "skipping a line that is not a key share"; continue ;; esac
        umask 077
        printf '{"key":"%s"}' "$share" > "$BODY"
        wget -q -T 10 -O /dev/null --post-file="$BODY" "$ADDR/v1/sys/unseal" 2>/dev/null || true
        rm -f "$BODY"
        submitted=$((submitted + 1))
        rc=0; sealed || rc=$?
        if [ "$rc" -eq 1 ]; then
            log "Vault unsealed after $submitted share(s)"
            return 0
        fi
    done < "$KEYS"
    log "Vault is still sealed after $submitted share(s); check $KEYS"
    return 1
}

log "watching $ADDR every ${INTERVAL}s"
while :; do
    rc=0; sealed || rc=$?
    if [ "$rc" -eq 0 ]; then
        unseal || true
    fi
    sleep "$INTERVAL"
done
