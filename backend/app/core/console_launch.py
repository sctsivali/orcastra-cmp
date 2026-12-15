"""Console links an integration key hands to a customer, and the console sessions they open.

The flow, for a billing integration sending its customer into their own instance:

1. POST /integrations/console-tickets (the key) mints a launch token, single use, about a minute.
   The link carries it in its fragment, which a browser never sends to a server, so no access log,
   proxy or Referer header holds it.
2. POST /console-launch/redeem (no login) spends the token and opens a console session: a second
   token the page keeps for its own tab, good for one instance and one kind of socket for at most
   INTEGRATION_CONSOLE_SESSION_MAX_MINUTES.
3. POST /console-launch/tickets turns the session into socket tickets (core/ws_ticket.py), as often
   as the page reconnects. The terminal and console sockets admit such a ticket as a
   KeyConsolePrincipal and check the key, not a person, on connect and every minute after.

important: each token lives in its own WsTicketStore with its own prefix and MAC context, so a
launch token, a session token and a socket ticket can never be spent as one another, and Redis
holds only their digests. The customer the integration names is sealed with the deployment's Redis
encryption key in the launch token and the session, and socket tickets do not carry it at all. Every step re-checks the key (services/key_console_gate.py), so a key
revoked, rotated or stripped of `console.open` stops the next step and closes what is open.
"""

import json
import logging
import time
from dataclasses import asdict, dataclass, replace
from typing import Any, Dict, Optional, Tuple

from app.core.encryption import EncryptionError, get_encryption
from app.core.ws_ticket import TicketClaims, WsTarget, ticket_digest
from app.core.ws_ticket_store import TicketStoreUnavailable, WsTicketStore

logger = logging.getLogger(__name__)

KINDS = ("console", "terminal")
PRINCIPAL_TYPE = "integration_key"
# A launch token or session token read back after Redis expired it, bounded like a socket ticket.
_CLOCK_SKEW_SECONDS = 5.0


@dataclass(frozen=True)
class ConsoleSubject:
    """Who the integration says the link is for. Recorded, never trusted as identity."""

    external_id: Optional[str] = None
    email: Optional[str] = None

    def to_dict(self) -> Dict[str, Optional[str]]:
        return {"external_id": self.external_id, "email": self.email}

    @classmethod
    def from_dict(cls, body: Any) -> "ConsoleSubject":
        body = body if isinstance(body, dict) else {}
        external_id, email = body.get("external_id"), body.get("email")
        return cls(
            external_id=str(external_id) if external_id else None,
            email=str(email) if email else None,
        )


def seal_subject(subject: ConsoleSubject) -> Optional[str]:
    """The subject encrypted with the deployment's Redis key, or None when it names nobody."""
    if subject.external_id is None and subject.email is None:
        return None
    return get_encryption().encrypt(json.dumps(subject.to_dict(), separators=(",", ":")))


def unseal_subject(sealed: Any) -> ConsoleSubject:
    """The subject a grant sealed. One this worker cannot open (a worker that resolved a different
    key) reads as nobody: the console still opens, and only the audit's subject is lost."""
    if not sealed:
        return ConsoleSubject()
    try:
        return ConsoleSubject.from_dict(json.loads(get_encryption().decrypt(str(sealed))))
    except (EncryptionError, ValueError, TypeError):
        logger.warning("A console session's customer could not be unsealed; it is recorded without one")
        return ConsoleSubject()


@dataclass(frozen=True)
class KeyConsoleGrant:
    """What a launch token, and then a console session, lets a browser open.

    `credential_marker` names the secret the key minted it with (key_console_gate), so rotating the
    secret ends every link and session minted with the replaced one.
    """

    key_id: str
    app_name: Optional[str]
    credential_marker: str
    kind: str
    target: WsTarget
    subject: ConsoleSubject
    session_seconds: int
    instance_type: str
    minted_at: float
    # Set when a session opens: the hard end of everything opened from it.
    expires_at: Optional[float] = None
    # The instance's volatile.uuid at mint, so a later instance under the same name opens nothing.
    instance_uuid: Optional[str] = None

    def to_json(self) -> str:
        """The grant as its store keeps it. Raises EncryptionError when the subject cannot be sealed."""
        body = asdict(self)
        body["target"] = asdict(self.target)
        body.pop("subject")
        body["subject_sealed"] = seal_subject(self.subject)
        return json.dumps(body, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "KeyConsoleGrant":
        body = json.loads(raw)
        target = body.get("target") or {}
        kind = str(body["kind"])
        if kind not in KINDS:
            raise ValueError("unknown console kind")
        expires_at = body.get("expires_at")
        return cls(
            key_id=str(body["key_id"]),
            app_name=str(body["app_name"]) if body.get("app_name") else None,
            credential_marker=str(body["credential_marker"]),
            kind=kind,
            target=WsTarget(**{key: target.get(key) for key in ("host", "project", "instance", "console_type")}),
            # A grant written before sealing (in Redis across a deploy) still names its subject.
            subject=unseal_subject(body["subject_sealed"]) if "subject_sealed" in body else ConsoleSubject.from_dict(body.get("subject")),
            session_seconds=int(body["session_seconds"]),
            instance_type=str(body.get("instance_type") or "container"),
            minted_at=float(body["minted_at"]),
            expires_at=float(expires_at) if isinstance(expires_at, (int, float)) else None,
            instance_uuid=str(body["instance_uuid"]) if body.get("instance_uuid") else None,
        )


@dataclass(frozen=True)
class KeyConsolePrincipal:
    """Who opened a socket from a console session: an integration key, for the subject it named.

    important: deliberately not an AuthenticatedUser. Every check a person's socket runs (org scope
    from their email, break-glass by email, Authentik every minute) would refuse a key or, worse,
    read it as unrestricted; the sockets branch on this type and run the key's own checks instead.
    """

    key_id: str
    app_name: Optional[str]
    credential_marker: str
    session_digest: str
    expires_at: float
    target: WsTarget
    kind: str

    @property
    def label(self) -> str:
        """For log lines: the key, never the subject's email."""
        return f"key {self.key_id}"


_launch_store: Optional[WsTicketStore] = None
_session_store: Optional[WsTicketStore] = None


def get_launch_store() -> WsTicketStore:
    global _launch_store
    if _launch_store is None:
        _launch_store = WsTicketStore(
            ticket_prefix="orcastra:console_launch",
            budget_prefix="orcastra:console_launch_budget",
            mac_context=b"orcastra:console-launch:v1",
        )
    return _launch_store


def get_session_store() -> WsTicketStore:
    global _session_store
    if _session_store is None:
        _session_store = WsTicketStore(
            ticket_prefix="orcastra:console_session",
            budget_prefix="orcastra:console_session_budget",
            mac_context=b"orcastra:console-session:v1",
        )
    return _session_store


def set_stores(launch: Optional[WsTicketStore], session: Optional[WsTicketStore]) -> None:
    """Replace the process's stores. For tests."""
    global _launch_store, _session_store
    _launch_store, _session_store = launch, session


def _launch_ttl() -> int:
    from app.core.config import get_settings

    return int(get_settings().integration_console_launch_ttl_seconds)


def _budget_key(key_id: str) -> str:
    return f"key:{key_id}"


def _stored(grant: KeyConsoleGrant) -> str:
    """The grant as a store keeps it. No key to seal the subject with is an unavailable store:
    a customer's name is never kept in the clear instead."""
    try:
        return grant.to_json()
    except EncryptionError:
        logger.error("A console link was refused: no encryption key to seal its customer with")
        raise TicketStoreUnavailable("no encryption key") from None


async def mint_launch(grant: KeyConsoleGrant) -> str:
    """A launch token for `grant`. Raises the store's budget and unavailability errors."""
    return await get_launch_store().mint(_budget_key(grant.key_id), _stored(grant), ttl_seconds=_launch_ttl())


async def redeem_launch(token: str) -> Optional[KeyConsoleGrant]:
    """The grant a launch token carries, spent as it is read. None for anything else."""
    raw = await get_launch_store().redeem(token)
    if raw is None:
        return None
    try:
        grant = KeyConsoleGrant.from_json(raw)
    except (KeyError, TypeError, ValueError):
        return None
    if grant.minted_at + _launch_ttl() + _CLOCK_SKEW_SECONDS < time.time():
        return None
    return grant


async def open_session(grant: KeyConsoleGrant) -> Tuple[str, KeyConsoleGrant]:
    """A session token for a redeemed launch, and the grant as the session holds it."""
    session = replace(grant, expires_at=time.time() + grant.session_seconds)
    token = await get_session_store().mint(
        _budget_key(grant.key_id), _stored(session), ttl_seconds=grant.session_seconds,
    )
    return token, session


def _live(raw: Optional[str]) -> Optional[KeyConsoleGrant]:
    if raw is None:
        return None
    try:
        grant = KeyConsoleGrant.from_json(raw)
    except (KeyError, TypeError, ValueError):
        return None
    if grant.expires_at is None or grant.expires_at <= time.time():
        return None
    return grant


async def read_session(token: str) -> Optional[Tuple[str, KeyConsoleGrant]]:
    """The session a token names and its digest, while it lasts. Raises TicketStoreUnavailable."""
    if not token or len(token) > 128:
        return None
    digest = ticket_digest(token)
    grant = _live(await get_session_store().peek_digest(digest))
    return (digest, grant) if grant is not None else None


async def read_session_digest(digest: str) -> Optional[KeyConsoleGrant]:
    """The session by its digest, as a socket's ticket names it. Raises TicketStoreUnavailable."""
    return _live(await get_session_store().peek_digest(digest))


async def end_session(digest: str) -> None:
    """End a session for good: the key may no longer open it. A later change that would allow the
    key again (the capability re-granted, the grant restored) must not revive a link already out."""
    await get_session_store().discard_digest(digest)


def ticket_claims(grant: KeyConsoleGrant, session_digest: str) -> TicketClaims:
    """Socket-ticket claims for a session: its kind and target, and the key in place of a person."""
    return TicketClaims(
        kind=grant.kind,
        target=grant.target,
        user_id=f"{PRINCIPAL_TYPE}:{grant.key_id}",
        email=None,
        name=None,
        groups=(),
        roles=(),
        claims={},
        session_exp=grant.expires_at,
        minted_at=time.time(),
        principal={
            "type": PRINCIPAL_TYPE,
            "key_id": grant.key_id,
            "app_name": grant.app_name,
            "credential_marker": grant.credential_marker,
            # No subject: the socket reads it from the session (services/key_console_socket.py).
            "session": session_digest,
        },
    )


def principal_from(claims: TicketClaims) -> Optional[KeyConsolePrincipal]:
    """The key principal a redeemed ticket carries, or None for a person's ticket.

    A malformed principal block raises ValueError: a signed ticket that claims to be a key's and
    cannot say which key opens nothing.
    """
    block = claims.principal
    if block is None:
        return None
    if block.get("type") != PRINCIPAL_TYPE or claims.kind not in KINDS or claims.session_exp is None:
        raise ValueError("unreadable principal")
    key_id, marker, session = block.get("key_id"), block.get("credential_marker"), block.get("session")
    if not (isinstance(key_id, str) and key_id and isinstance(marker, str) and marker
            and isinstance(session, str) and len(session) == 64):
        raise ValueError("unreadable principal")
    app_name = block.get("app_name")
    return KeyConsolePrincipal(
        key_id=key_id,
        app_name=str(app_name) if app_name else None,
        credential_marker=marker,
        session_digest=session,
        expires_at=float(claims.session_exp),
        target=claims.target,
        kind=claims.kind,
    )
