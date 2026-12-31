"""The address the snap sends browsers to.

    address.py url             https://ADDRESS[:PORT]
    address.py show [--save]   ADDRESS https://ADDRESS[:PORT]

`snap set orcastra host=...` decides when it is set. Without it the address of the default route
does, with two rules on top: an address this host still has is kept (a VPN or a second card must not
move the dashboard), and before the network is up the last good address stays in use.
--save remembers the address in $SNAP_COMMON/.address; it needs root.
"""

import ipaddress
import os
import socket
import subprocess
import sys
from pathlib import Path

import internal

LOOPBACK = "127.0.0.1"
DEFAULT_PORT = "6969"
# Linux: IPV6_ADDR_PREFERENCES and IPV6_PREFER_SRC_PUBLIC. A temporary address changes by itself.
_PREFERENCES, _PUBLIC = 72, 2


def reachable(address):
    """Another machine could open this address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def _source(family, target):
    """The address the kernel would use towards the outside. A UDP connect sends nothing."""
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            if family == socket.AF_INET6:
                probe.setsockopt(socket.IPPROTO_IPV6, _PREFERENCES, _PUBLIC)
            probe.connect((target, 9))
            found = probe.getsockname()[0]
    except OSError:
        return ""
    return found if reachable(found) else ""


def lookup():
    """The default route's IPv4 and IPv6 address, each empty without one."""
    return _source(socket.AF_INET, "192.0.2.1"), _source(socket.AF_INET6, "2001:db8::1")


def is_local(address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((address, 0))
        return True
    except OSError:
        return False


def choose(configured, last, live4, live6, local, *, settled):
    """`settled` is False while a service starts, when DHCP may still be on its way."""
    if configured:
        return configured
    if last and local(last) and (":" not in last or not live4):
        return last
    if live4:
        return live4
    if live6 and (settled or not last):
        return live6
    return last or LOOPBACK


def _remembered(data):
    """The last good address; an install that comes from 1.0.0 has it in its certificate only."""
    for name in (".address", "certs/.host"):
        try:
            kept = (data / name).read_text().split()[0]
        except (OSError, IndexError):
            continue
        if reachable(kept):
            return kept
    return ""


def current(configured, data, *, save, settled=False):
    last = _remembered(data)
    live4, live6 = ("", "") if configured else lookup()
    chosen = choose(configured, last, live4, live6, is_local, settled=settled)
    if save and not configured and reachable(chosen):
        kept = data / ".address"
        if not kept.exists() or kept.read_text().strip() != chosen:
            fresh = data / f".address.{os.getpid()}"
            fresh.write_text(chosen + "\n")
            fresh.chmod(0o644)
            fresh.replace(kept)
    return chosen


def has_ipv6():
    """nginx listens on IPv6 wherever the host has it, as Docker does. A name can lead there, and another
    user of the host could listen on the side that is left free."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::", 0))
    except OSError:
        return False
    return True


def listens_on_ipv6(port):
    """Asked as nginx starts. Another program that has the IPv6 side does not stop the dashboard on IPv4;
    `orcastra status` says so."""
    return has_ipv6() and not internal.taken(int(port), (socket.AF_INET6,))


def url_of(host, port):
    host = f"[{host}]" if ":" in host else host
    return f"https://{host}" if port == "443" else f"https://{host}:{port}"


def setting(name):
    try:
        done = subprocess.run(["snapctl", "get", name], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def current_pair(data, *, save=False, settled=False):
    host = current(setting("host"), data, save=save, settled=settled)
    return host, url_of(host, setting("https-port") or DEFAULT_PORT)


def main(argv):
    data, save = Path(os.environ["SNAP_COMMON"]), "--save" in argv
    if argv[:1] == ["url"]:
        print(current_pair(data)[1])
    elif argv[:1] == ["ipv6"]:
        return 0 if has_ipv6() else 1
    elif argv[:1] == ["show"]:
        print(*current_pair(data, save=save))
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
