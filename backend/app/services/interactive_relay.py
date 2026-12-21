"""What the console and terminal proxies share: how a browser socket is closed, and output flow.

A proxy that just returns lets uvicorn drop TCP with no close frame; the browser sees 1006, which
the clients read as "network dropped, reconnect", so an exited shell would reconnect into a new
one. Every ending closes with a code the client acts on: 1000 ended on the instance side (no
automatic reconnect), 1011 the link to the instance broke (reconnect may work), 1012 the instance
powered down (reconnect once it runs), 4404 the session cannot start (reconnecting will not help),
4409 another viewer took the display, which QEMU serves to one (taking it back is the operator's
call). ws_session_guard sends 4403 when access ends mid-session; 4423 means Migration Center
fenced the instance while the session was starting. Access refusals (4401, 4403, 4428, 4423)
carry a reason token instead of a sentence; core/ws_close.py lists them.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

CLOSE_NORMAL = 1000
CLOSE_UPSTREAM = 1011
CLOSE_POWERED_DOWN = 1012
CLOSE_TAKEN_OVER = 4409
CLOSE_UNAVAILABLE = 4404

# RFC 6455 caps a close reason at 123 bytes; a longer one makes the close frame itself fail, and
# the browser then sees 1006.
_MAX_REASON_BYTES = 120


# C0, DEL and C1, then the format characters that reorder what a reader sees.
_UNPRINTABLE = re.compile("[\\x00-\\x1f\\x7f-\\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def plain_text(text: str) -> str:
    """``text`` with nothing a terminal would execute.

    important: a refusal echoes what the browser asked for, and the browser writes it to xterm, so
    a crafted instance name must not arrive as an escape sequence. The client strips this too.
    """
    return _UNPRINTABLE.sub(" ", text or "").strip()


def close_reason(text: str) -> str:
    """``text`` cut to fit a close frame, on a character boundary."""
    raw = plain_text(text).encode("utf-8")
    if len(raw) <= _MAX_REASON_BYTES:
        return raw.decode("utf-8")
    return raw[: _MAX_REASON_BYTES - 3].decode("utf-8", errors="ignore").rstrip() + "..."


# Why a session ended, for its disconnect row (session_audit_logs.end_reason). A relay's own close
# is named by its code; an access close (core/ws_close.py) already carries a token and keeps it.
END_CLIENT_CLOSED = "client_closed"
END_TERMINATED = "terminated"  # an operator's kill (routers/console.py), read from session_registry
# What the browser is told when an operator's kill closes its session.
OPERATOR_ENDED = "An operator ended this session."
_UPSTREAM_ENDS = ("upstream_closed", "upstream_lost")
_END_BY_CODE = {
    CLOSE_NORMAL: "upstream_closed",
    CLOSE_UPSTREAM: "upstream_lost",
    CLOSE_UNAVAILABLE: "setup_failed",
    CLOSE_POWERED_DOWN: "powered_down",
    CLOSE_TAKEN_OVER: "taken_over",
}


async def end_reason(websocket: Any, host: str, session_id: Optional[str]) -> str:
    """Why the session on ``websocket`` ended: the first close this server sent it, else the
    browser left. A close from the instance's side may be an operator's kill, which deleting the
    operation looks like from here, so the kill route's mark is read for those.
    """
    from app.core.ws_close import server_close_reason
    from app.services.session_registry import get_session_registry

    reason = server_close_reason(websocket) or END_CLIENT_CLOSED
    if session_id and reason in _UPSTREAM_ENDS and await get_session_registry().take_ended(host, session_id) == END_TERMINATED:
        reason = END_TERMINATED
    return reason


async def close_browser(websocket: Any, code: int, reason: str = "") -> None:
    """Close the browser's socket with ``code``; a socket that is already gone is fine."""
    from app.core.ws_close import note_server_close

    note_server_close(websocket, _END_BY_CODE.get(code) or reason)
    try:
        await websocket.close(code=code, reason=close_reason(reason))
    except Exception:  # noqa: BLE001 - already closed or never accepted
        pass


class StoppedDuringSetup(Exception):
    """An operator's kill landed while the session's sockets were still opening.

    stop_relay could close only the browser then. The proxy raises this once the sockets are
    assigned, so its cleanup closes them and the session ends as terminated instead of telling a
    closed browser "ready" and failing the send.
    """


async def stop_relay(websocket: Any, *upstream: Any) -> None:
    """An operator's kill: tell the browser who ended the session, then close the operation's
    sockets, which ends the operation on the cluster. The relay's own cleanup follows."""
    from app.core.ws_close import note_server_close

    note_server_close(websocket, END_TERMINATED)
    await close_browser(websocket, CLOSE_NORMAL, OPERATOR_ENDED)
    for socket in upstream:
        if socket is None:
            continue
        try:
            await socket.close()
        except Exception:  # noqa: BLE001 - already closed
            pass


class OutputWindow:
    """Bounds how much PTY output is in flight to a browser that ACKs what it has drawn.

    TCP backpressure bounds the socket but not the browser: xterm queues every write it is handed,
    so `yes` or a large `cat` would grow the tab until it stalls. The client ACKs bytes once xterm
    has parsed them; past HIGH_WATER unacknowledged bytes the forwarder waits until ACKs bring it
    under LOW_WATER. Interactive output never comes near either mark.

    A client that never said it ACKs (ex; a tab running an older build) is never paused.
    """

    HIGH_WATER = 2 * 1024 * 1024
    LOW_WATER = 512 * 1024

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self._unacked = 0
        self._open = asyncio.Event()
        self._open.set()

    async def before_send(self) -> None:
        if self.enabled and self._unacked >= self.HIGH_WATER:
            self._open.clear()
            await self._open.wait()

    def sent(self, count: int) -> None:
        if self.enabled:
            self._unacked += count

    def ack(self, count: Any) -> None:
        try:
            acked = int(count)
        except (TypeError, ValueError):
            return
        if acked <= 0:
            return
        self._unacked = max(0, self._unacked - acked)
        if self._unacked < self.LOW_WATER:
            self._open.set()

    def release(self) -> None:
        """Let a paused forwarder go, so shutdown never waits on an ACK that will not come."""
        self._open.set()
