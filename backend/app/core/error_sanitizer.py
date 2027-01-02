"""One place that decides what an error message may tell a client.

`lib/api.ts` surfaces the backend's `detail` verbatim as `error.message`, and many handlers answer
with `detail=str(e)`. That exception text comes from pylxd, requests, asyncpg and hvac, and it can
carry a cluster's control-plane URL and port, a TLS failure naming the certificate, a filesystem or
Vault path, or a SQL fragment. Most of those routes serve tenants. This is the single choke point,
applied to server faults only.

A 4xx is usually the caller's own input described back to them, the message an integrator needs to
fix the request, so it is left alone. A 5xx is the server failing; the caller gets a stable
reference that ties their report to the full text in the server log.
"""

import re
import uuid
from typing import Any, Dict, Tuple

# URLs, and any path-looking run of two or more segments. The text has no known shape, so this
# prefers removing something harmless over keeping an endpoint.
_SENSITIVE = re.compile(r"(https?://\S+|(?:/[\w.\-]+){2,})")
# requests and urllib3 name the peer in shapes that are neither a URL nor a path: a pool or a
# connection repr (`HTTPSConnectionPool(host='192.0.2.10', port=8443)`,
# `<urllib3.connection.HTTPSConnection object at 0x7f..>`), bare `host=`/`port=` pairs, "Connection
# to 192.0.2.10 timed out", "Failed to resolve 'lxd.example'" and a certificate's host name.
_ENDPOINT_SHAPES = (
    (re.compile(r"HTTPS?ConnectionPool\([^)]*\)"), "[redacted]"),
    (re.compile(r"<[\w.]*HTTPS?Connection[^>]*>"), "[redacted]"),
    (re.compile(r"\b(?:host|port)=(?:'[^']*'|\"[^\"]*\"|[^\s,;)]+)"), "[redacted]"),
    # A bare peer, ex; a daemon's "dial tcp 192.0.2.10:8443: connect: connection refused".
    (re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}\b|\[[0-9A-Fa-f:.]+(?:%\w+)?\]:\d{1,5}\b"), "[redacted]"),
    (re.compile(r"(Connection to )\S+( timed out)"), r"\1[redacted]\2"),
    (re.compile(r"(Failed to resolve )'[^']*'"), r"\1[redacted]"),
    (re.compile(r"(not valid for |hostname )'[^']*'"), r"\1[redacted]"),
)
_SECRET_LABEL = (
    r"password|token|secret|authorization|cookie|certificate|credential|"
    r"private[_-]?key|client[_-]?secret"
)
_BARE_TOKEN_PATTERNS = (
    re.compile(
        r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{12,}\."
        r"[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}(?![A-Za-z0-9_-])"
    ),
    re.compile(
        r"(?<![A-Za-z0-9_-])(?:github_pat_|gh[pousr]_|glpat-|sk-|xox[baprs]-)"
        r"[A-Za-z0-9_-]{12,}(?![A-Za-z0-9_-])",
        flags=re.IGNORECASE,
    ),
    re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"),
)

# "ticket" covers the single-use WebSocket tickets. They are worthless once redeemed, but a line
# written before the socket connects still holds a live one.
SENSITIVE_PARAM_STEMS = (
    "token", "password", "secret", "api_key", "apikey", "api-key",
    "authorization", "auth", "credential", "signature", "code", "key", "ticket",
)
_QUERY_PAIR = re.compile(r"([?&;])([^=&#\s\"']+)=([^&#;\s\"']*)")

GENERIC_SERVER_ERROR = "Internal server error"


def sanitize_error(message: object, limit: int = 300) -> str:
    """Redact URLs and paths from a message that is still worth showing.

    Used where a specific message helps and the text is only partly ours, ex; a cluster driver
    error surfaced on a 4xx. `main.py` uses `reference_for` instead for server faults.
    """
    try:
        text = "" if message is None else str(message)
    except Exception:  # noqa: BLE001 - error reporting itself must remain best-effort
        text = "Error details unavailable"
    for shape, replacement in _ENDPOINT_SHAPES:
        text = shape.sub(replacement, text)
    text = _SENSITIVE.sub("[redacted]", text)
    text = re.sub(
        rf"(?i)({_SECRET_LABEL})\s*[:=]\s*[^\s,;]+",
        r"\1=[redacted]",
        text,
    )
    for pattern in _BARE_TOKEN_PATTERNS:
        text = pattern.sub("[redacted-token]", text)
    return text.strip()[:limit]


# Where urllib3's own text starts. It runs to the end of the message and may be cut there by the
# length limit, so everything from the first marker on is replaced as one piece.
_TRANSPORT_START = re.compile(
    r"HTTPS?ConnectionPool\(|<[\w.]*HTTPS?Connection|\[redacted\]: (?:Max retries exceeded|Read timed out)|"
    r"Max retries exceeded|\(?'Connection aborted"
)
_TRANSPORT_PHRASES = (
    (re.compile(r"ReadTimeout|Read timed out", re.IGNORECASE), "the cluster did not answer in time"),
    (re.compile(r"ConnectTimeout|timed out", re.IGNORECASE), "the cluster could not be reached in time"),
    (re.compile(r"SSLError|CERTIFICATE_VERIFY|SSL:", re.IGNORECASE), "the secure connection to the cluster failed"),
)
_UNREACHABLE = "the cluster could not be reached"

def plain_transport(text: str) -> str:
    """`text` with an HTTP library's connection error replaced by one sentence."""
    found = _TRANSPORT_START.search(text)
    if found is None:
        return text
    tail = text[found.start():]
    phrase = next((phrase for shape, phrase in _TRANSPORT_PHRASES if shape.search(tail)), _UNREACHABLE)
    return text[:found.start()] + phrase


def cluster_error_text(message: object, limit: int = 300) -> str:
    """A cluster driver's error as a client may read it: a transport failure in one sentence, the
    daemon's own words redacted."""
    try:
        text = "" if message is None else str(message)
    except Exception:  # noqa: BLE001 - error reporting itself must remain best-effort
        text = "Error details unavailable"
    return sanitize_error(plain_transport(text), limit=limit)


def reference_for(exc: BaseException) -> Tuple[str, str]:
    """A short reference id and the full text to log against it.

    The id is what the client sees. It is random rather than derived from the message, so it
    cannot be used to confirm whether two different callers hit the same internal failure.
    """
    reference = uuid.uuid4().hex[:8]
    return reference, f"{type(exc).__name__}: {exc}"


def client_detail(reference: str) -> str:
    return f"{GENERIC_SERVER_ERROR}. Reference: {reference}"


# The structured 5xx answers a client acts on, by status, each with the message used when the
# raising handler gave none. Only these keep their shape, `{error, message}` or `{code, message}`
# as the handler keyed it; any other detail is flattened to sanitized text, so a handler cannot
# ship arbitrary fields to a client.
_STRUCTURED_5XX: Dict[int, Dict[str, str]] = {
    502: {
        "snapshot_outcome_unknown": "Check this instance's snapshots before trying again.",
        "snapshot_terminal_failure": "The cluster did not complete the snapshot.",
        "vault_error": "Vault refused the unseal request.",
        # services/instance_files/errors.py: the file explorer branches on these.
        "guest_protocol_error": "The guest answered in a way this service does not accept.",
        "guest_io_error": "The guest could not complete this operation.",
        "read_only_fs": "This filesystem is read only.",
        "cluster_refused": "The cluster refused this service's certificate.",
        # routers/my_keys.py: the record stays so the key can be revoked again.
        "key_not_revoked": "The cluster did not confirm the key was removed, so it was kept.",
        # services/instance_credentials/reader.py: an integration stops retrying on this one.
        "guest_read_failed": "The guest could not send this file.",
        # services/guest_credentials/errors.py: the credentials panel names the step that failed.
        "guest_command_failed": "The guest could not complete this change.",
        "user_create_failed": "The guest could not create this account.",
        "user_sudo_failed": "The guest could not change this account's sudo group.",
        "password_set_failed": "The guest could not set this password.",
        "password_expire_failed": "The guest could not require a password change at next login.",
        "password_lock_failed": "The guest could not lock this password.",
        "key_write_failed": "The guest could not write this account's authorized_keys.",
    },
    503: {
        # routers/cluster_registration.py: the clusters page shows the commands it carries.
        "cluster_delete_incomplete": "Part of the cluster's registration could not be deleted.",
        "authority_unavailable": "Current access could not be verified. Retry shortly.",
        "identity_provider_unavailable": (
            "The identity provider could not be reached to verify this sign-in. Retry shortly."
        ),
        "vault_unavailable": (
            "Cluster data cannot be read because the secret store (Vault) is sealed, unavailable "
            "or refusing the dashboard's token."
        ),
        # routers/integrations.py: API keys live in Vault too, so a sealed Vault is neither an
        # invalid key nor an empty key list.
        "api_key_store_unavailable": (
            "API keys cannot be read or written because the secret store (Vault) is sealed, "
            "unavailable or refusing the dashboard's token."
        ),
        # routers/my_keys.py: the same for issued LXD keys.
        "key_store_unavailable": (
            "Keys cannot be read because the secret store (Vault) is sealed, unavailable or "
            "refusing the dashboard's token."
        ),
        # Host Health's unseal (routers/host_health.py): the dialog tells "nothing was sent" apart
        # from "sent, not confirmed", so the operator knows whether to check progress first.
        "vault_unreachable": "Vault did not answer. Check the progress before entering the key again.",
        "vault_unconfirmed": "Vault did not confirm the request. Check the progress before entering the key again.",
        "unseal_busy": "Another unseal request is still being processed. Try again in a moment.",
        "agent_unavailable": "The guest agent is not reachable inside this virtual machine.",
        "cluster_unreachable": "The cluster did not answer.",
        "cluster_unregistered": "The cluster is no longer registered, so Orcastra cannot reach it.",
        # services/instance_credentials: retried after Retry-After (5 s busy, up to 120 s resting,
        # 60 s budget store); without the code a client cannot tell them from a dead cluster.
        "guest_cooling_down": "This instance did not answer in time a moment ago. Try again later.",
        "busy": "Too many reads are running. Try again shortly.",
        "budget_unavailable": "Reads are paused for a moment. Try again shortly.",
        "cluster_not_pinned": "This cluster's certificate could not be confirmed, so nothing was sent.",
        "unsupported_server": "This cluster does not offer file access.",
        "feature_disabled": "File access is turned off on this deployment.",
        "guest_disconnected": "The connection to the guest closed. The instance may have stopped.",
        # frontend isProjectDeleteUnknown follows the project on this code instead of failing.
        "project_write_unknown": "This project change may still finish. Refresh before retrying.",
        "CREATE_PREFLIGHT_UNAVAILABLE": "Instance preflight is busy or timed out. Try again shortly.",
        "LXD_UNAVAILABLE": "The target cluster is unavailable. The create was not submitted.",
        "operation_cancel_temporarily_unavailable": "Operation cancellation is temporarily unavailable. Retry shortly.",
        "operation_cancel_outcome_unknown": "The cluster may have accepted the cancellation. Refresh before retrying.",
    },
    504: {
        "guest_timeout": "The guest did not answer in time. It may be busy or still starting.",
        # Sent but unconfirmed: the panel tells this apart from a refusal, so the previous password
        # is not assumed to still work.
        "credential_outcome_unknown": (
            "The change was sent but the guest did not confirm it. Check the account before relying on it."
        ),
    },
    507: {
        "no_space": "The guest does not have enough free space.",
    },
}


def public_server_detail(status_code: int, detail: Any, reference: str) -> Any:
    """What a client is shown for a 5xx, decided in one place for REST and MCP alike.

    A 500 is an unexpected fault whose text is a driver or database exception, so it becomes a
    reference. A 502/503/504/507 is an answer this application wrote ("cluster X recently
    unreachable"), so its message stays with URLs and paths stripped. An allowlisted structured
    code keeps its shape so the client can act on it; flattened to a string it would reach the
    browser as a dict repr the client's mapping cannot match.
    """
    if status_code not in (502, 503, 504, 507):
        return client_detail(reference)
    codes = _STRUCTURED_5XX.get(status_code, {})
    if not isinstance(detail, dict):
        return sanitize_error(str(detail))
    message = detail.get("message")
    for key in ("error", "code"):
        code = detail.get(key)
        if isinstance(code, str) and code in codes:
            shown: Dict[str, Any] = {
                key: code,
                "message": sanitize_error(message if isinstance(message, str) else codes[code]),
            }
            # One by one, so the length limit cannot cut a command in half.
            commands = detail.get("commands")
            if isinstance(commands, list) and commands:
                shown["commands"] = [sanitize_error(command) for command in commands]
            return shown
    # important: never str() a dict. The operator reads this text, and a repr hides the code from
    # the client that branches on it.
    return sanitize_error(message) if isinstance(message, str) else client_detail(reference)


def is_sensitive_param(name: str) -> bool:
    """Whether a parameter name looks like a credential (structured and Uvicorn access logs)."""
    from urllib.parse import unquote_plus

    lowered = unquote_plus(name or "").lower()
    return any(stem in lowered for stem in SENSITIVE_PARAM_STEMS)


def redact_query_secrets(text: str) -> str:
    """Redact credential values in free-text request and WebSocket handshake lines."""
    if not text or "=" not in text:
        return text

    def replace(match: re.Match[str]) -> str:
        separator, name = match.group(1), match.group(2)
        if is_sensitive_param(name):
            return f"{separator}{name}=[REDACTED]"
        return match.group(0)

    return _QUERY_PAIR.sub(replace, text)


# A database error repeats the values that caused it: Postgres puts the offending key or the whole
# failing row in DETAIL and quotes the input of a data error, and asyncpg names the argument it
# could not encode. Those are emails, addresses and key ids, and the backend log is shipped to
# OpenSearch. The error class, the constraint and the SQL (with $n placeholders) stay. Bound
# parameters are also hidden at the engine (hide_parameters); this is the layer for everything
# that formats an error itself.
#
# important: a value may hold a newline or a quote of its own, so a value runs to the next part
# SQLAlchemy or a traceback adds, not to the end of the line or the next quote.
_DB_VALUE_END = (
    r"(?=\n(?:HINT:|\[SQL:|\[SQL parameters|\[parameters:|\(Background on|Traceback|"
    r"The above exception|During handling)|\n\n|\Z)"
)
# important: every pattern either always matches to _DB_VALUE_END once its fixed prefix is found,
# or bounds what it scans before it can fail. An unbounded run that can fail ("[^:\n]+: ") is tried
# again at every position, so a long request path would cost seconds on the event loop: the access
# log line carries the path and passes through this filter.
_DB_VALUE_PATTERNS = tuple(
    (re.compile(pattern, re.DOTALL), replacement)
    for pattern, replacement in (
        # Postgres: the key or the whole row that failed.
        (r"(DETAIL:)[ \t]*.*?" + _DB_VALUE_END, r"\1  [redacted]"),
        # SQLAlchemy without hide_parameters.
        (r"(\[parameters: )[^\n]*", r"\1redacted]"),
        # asyncpg could not encode an argument, also inside an executemany() sequence.
        (
            r"(invalid input for query argument \$\d+"
            r"(?: in element #\d+ of executemany\(\) sequence)?:).*?" + _DB_VALUE_END,
            r"\1 [redacted]",
        ),
        # Postgres data errors that quote their input.
        (r"(invalid input (?:syntax|value) for [^:\n]{1,64}: ).*?" + _DB_VALUE_END, r"\1[redacted]"),
        (r"((?:date/time|interval) field value out of range: ).*?" + _DB_VALUE_END, r"\1[redacted]"),
        (r"(malformed [^:\n]{1,64} literal: ).*?" + _DB_VALUE_END, r"\1[redacted]"),
        (r'(invalid byte sequence for encoding "[^"\n]{1,32}": ).*?' + _DB_VALUE_END, r"\1[redacted]"),
        (r'(\bvalue )"[^"\n]{0,256}"( is out of range)', r'\1"[redacted]"\2'),
        (r'(invalid hexadecimal digit: )"[^"\n]{0,8}"', r'\1"[redacted]"'),
        # asyncpg codec errors, the cause printed under a DataError's traceback.
        (r"(invalid UUID ).*?" + _DB_VALUE_END, r"\1[redacted]"),
        (r"(a bytes or str object expected, got ).*?" + _DB_VALUE_END, r"\1[redacted]"),
        (
            r'(invalid (?:address family|network prefix length|address length) in )"[^"\n]{0,256}"',
            r'\1"[redacted]"',
        ),
        (r"""(?:'[^'\n]{0,256}'|"[^"\n]{0,256}")( does not appear to be an IPv)""", r"[redacted]\1"),
    )
)
_DB_VALUE_MARKERS = (
    "DETAIL:", "[parameters:", "invalid input", "out of range", "malformed", "invalid byte sequence",
    "invalid UUID", "a bytes or str object expected", "invalid address", "invalid network",
    "does not appear to be an IPv", "invalid hexadecimal digit",
)


def redact_database_values(text: str) -> str:
    """The text with the values a database error quotes replaced by `[redacted]`."""
    if not text or not any(marker in text for marker in _DB_VALUE_MARKERS):
        return text
    for pattern, replacement in _DB_VALUE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def client_error_body(detail: Any) -> Dict[str, Any]:
    """The JSON body of a 4xx. An object detail with a string `message` also carries that message
    at the top level: coded refusals keep `detail.code` for clients that branch on it, and a client
    that reads only text no longer shows a bare status."""
    body: Dict[str, Any] = {"detail": detail}
    if isinstance(detail, dict) and isinstance(detail.get("message"), str) and detail["message"]:
        body["message"] = detail["message"]
    return body
