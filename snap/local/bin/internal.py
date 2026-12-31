"""Where the snap's services listen, for its Python scripts. common.sh has the same numbers.

    internal.py            exit 1 and name every one of these ports that another program holds
    internal.py PORT       the same, also for the IPv6 side of this port, which 1.0.0 did not use
    internal.py exposed    exit 0 when the user that runs this may listen on them

Only root can listen below 1024, so no other user of the host can take the place of a service while it
is down. Below 512, because NFS and rpc services pick theirs between 512 and 1023.
"""

import errno
import socket
import sys

BAO, BAO_CLUSTER, BACKEND, FRONTEND = PORTS = (334, 335, 336, 337)
BAO_URL, BACKEND_URL, FRONTEND_URL = (f"http://127.0.0.1:{port}" for port in (BAO, BACKEND, FRONTEND))


def taken(port, families=(socket.AF_INET, socket.AF_INET6)):
    """A program listens on this port, on any address of this host."""
    for family in families:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                # Without this a connection that just closed would count as a listener.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                probe.bind(("::" if family == socket.AF_INET6 else "0.0.0.0", port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
    return False


def exposed():
    """A host can lower the limit of 1024 for everybody, which rootless containers ask for."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", min(PORTS)))
    except OSError as exc:
        return exc.errno == errno.EADDRINUSE  # the right to the port is judged first
    return True


def main(asked=""):
    if asked == "exposed":
        return 0 if exposed() else 1
    held = [port for port in PORTS if taken(port)]
    if asked and taken(int(asked), (socket.AF_INET6,)):
        held.append(int(asked))
    for port in held:
        print(f"port {port} is used by another program on this host, and Orcastra needs it "
              f"(see: sudo ss -ltnp 'sport = :{port}')", file=sys.stderr)
    return 1 if held else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
