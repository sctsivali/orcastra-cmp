"""What `snap set orcastra` accepts.

    snap_settings.py check HOST PORT CONSOLE CURRENT_PORT   exit 1 with the reason on stderr
    snap_settings.py clean HOST PORT CONSOLE                print HOST|PORT|CONSOLE with bad values dropped

`check` is for a value somebody sets now. `clean` is for what an older version stored: refusing it
would undo the update, so it goes back to its default and the log says so.
"""

import errno
import ipaddress
import re
import socket
import sys

DEFAULT_PORT = 6969
# PostgreSQL, Redis, OpenBao (API and cluster), backend, frontend: the same numbers as common.sh.
INTERNAL_PORTS = (54329, 63799, 18200, 18201, 14050, 12025)

_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
# A browser reads a name whose last part is a number as an IPv4 address.
_NUMERIC = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")
_NAME_RULE = ("is not a name or address a browser can open: use a DNS name (letters, digits, hyphens and dots), "
              "an IPv4 address or an IPv6 address")


def _shown(value):
    return "'" + value.encode("unicode_escape").decode()[:80] + "'"


def _ip_problem(ip, shown):
    if ip.is_unspecified:
        return f"{shown} means every address of this host, so a browser cannot open it"
    if ip.is_link_local:
        return f"{shown} is a link-local address, which works only on one network segment"
    if ip.is_multicast:
        return f"{shown} is a multicast address"
    if ip == ipaddress.IPv4Address("255.255.255.255"):
        return f"{shown} is the broadcast address"
    return None


def _shape_problem(value, shown):
    """What an operator most often types around the name."""
    if "://" in value:
        return f"{shown} is a URL: leave out https:// and give only the name or address"
    if re.fullmatch(r"(\[[^\]]*\]|[^:\[\]]+):[0-9]+", value):
        return f"{shown} carries a port: set the port with https-port"
    if value.startswith("[") and value.endswith("]"):
        return f"{shown}: write an IPv6 address without the brackets"
    if any(ord(c) > 127 for c in value):
        return f"{shown}: write an international name in its xn-- form"
    return None


def _name_problem(value, shown):
    if len(value) > 253 or not all(_LABEL.fullmatch(label) for label in value.split(".")):
        return f"{shown} {_NAME_RULE}"
    return None


def host_problem(value):
    """Why `host` cannot be this value, or None. Empty means: find the address."""
    if not value:
        return None
    shown = _shown(value)
    if problem := _shape_problem(value, shown):
        return problem
    if ":" in value and not value.strip("0123456789abcdefABCDEF:.%" + "ghijklmnopqrstuvwxyz"):
        try:
            if "%" in value:
                raise ValueError
            return _ip_problem(ipaddress.IPv6Address(value), shown)
        except ValueError:
            return f"{shown} is not an IPv6 address a browser can open"
    if _NUMERIC.fullmatch(value.rsplit(".", 1)[-1]):
        try:
            return _ip_problem(ipaddress.IPv4Address(value), shown)
        except ValueError:
            return f"{shown} is not an IPv4 address"
    return _name_problem(value, shown)


def console_problem(value, host):
    """Why `console-host` cannot be this value, or None. A browser sends no name for an address, so
    nginx could not tell the console apart from the dashboard: only a name works."""
    if not value:
        return None
    shown = _shown(value)
    if problem := _shape_problem(value, shown):
        return problem
    if ":" in value or _NUMERIC.fullmatch(value.rsplit(".", 1)[-1]):
        return f"{shown} is an address: the console needs a DNS name of its own"
    if problem := _name_problem(value, shown):
        return problem
    if value.lower() == host.lower():
        return f"{shown} is the dashboard's own name: the two have to differ"
    return None


def _taken(port):
    """Another program listens on this port, on any address nginx would need."""
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                # Without this a connection that just closed would count as a listener.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                probe.bind((address, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
    return False


def port_problem(value, current):
    """Why `https-port` cannot be this value, or None. `current` is the port nginx holds now."""
    shown = _shown(value)
    if not re.fullmatch(r"[1-9][0-9]{0,4}", value) or int(value) > 65535:
        return f"{shown} is not a port number between 1 and 65535"
    port = int(value)
    if port in INTERNAL_PORTS:
        return f"{shown} is used by Orcastra itself, choose another port"
    if port != current and _taken(port):
        return f"{shown} is already used by another program on this host (see: sudo ss -ltnp 'sport = :{port}')"
    return None


def main(argv):
    command, host, port, console = argv[:4]
    port = port or str(DEFAULT_PORT)
    if command == "check":
        problems = (("host", host_problem(host)), ("https-port", port_problem(port, int(argv[4] or DEFAULT_PORT))),
                    ("console-host", console_problem(console, host)))
        for name, problem in problems:
            if problem:
                print(f"{name}: {problem}", file=sys.stderr)
        return 1 if any(problem for _, problem in problems) else 0
    if command == "clean":
        bad_host, bad_console = host_problem(host), console_problem(console, host)
        # A port another program took is for the operator to settle; it is no reason to move the dashboard.
        bad_port = port_problem(port, int(port)) if port.isascii() and port.isdigit() else port_problem(port, None)
        for name, problem in (("host", bad_host), ("https-port", bad_port), ("console-host", bad_console)):
            if problem:
                print(f"[orcastra:settings] {name} is back to its default: {problem}", file=sys.stderr)
        print("|".join(("" if bad_host else host, str(DEFAULT_PORT) if bad_port else port, "" if bad_console else console)))
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
