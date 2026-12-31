"""nginx for the snap, made from the files Docker Mini mounts (mini/nginx).

    edge.py OUT CERTS HOST PORT CONSOLE

Writes nginx.conf, dashboard.conf and console.conf to OUT and, unless CERTS/custom exists, a
self-signed certificate for HOST and CONSOLE to CERTS. Only what differs between Docker and the snap
is changed; everything else, the security rules above all, is the Docker file line by line.
A line this expects and does not find is an error: the build tests stop there, not an install.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import address

BACKEND, FRONTEND = "http://127.0.0.1:14050", "http://127.0.0.1:12025"
UNUSED_NAME = "console.invalid"
# nginx answers these by itself: nothing upstream, or a certificate TLS turned down.
PAGES = """\
    # What this server says when the dashboard cannot: see conf/pages.
    error_page 502 503 504 /_orcastra/starting.$orcastra_answer_as;
    error_page 495 =400 /_orcastra/certificate.$orcastra_answer_as;
    location ^~ /_orcastra/ {
        internal;
        alias @PAGES@/;
        ssi on;
        gzip off;
        add_header Cache-Control "no-store" always;
        add_header Retry-After $orcastra_retry_after always;
        add_header Strict-Transport-Security "max-age=31536000" always;
        add_header Content-Security-Policy "default-src 'none'; style-src 'unsafe-inline'" always;
        add_header X-Content-Type-Options "nosniff" always;
    }
"""
_LEFT = re.compile(r"\$\{|//frontend|//backend|127\.0\.0\.11\b|/etc/nginx/certs|/var/log/nginx|\blisten 443 ssl;|\bhttp2 on\b")


def _swap(text, old, new, what):
    if not re.search(old, text, re.M):
        raise ValueError(f"mini/nginx has no {what} line this knows")
    return re.sub(old, lambda _: new, text, flags=re.M)


def server(text, *, port, data, secret, ipv6, console=UNUSED_NAME, certs=None, pages="/snap/orcastra/current/conf/pages"):
    """One of the Docker server files, for the snap's addresses and folders."""
    listen = "".join(f"    listen {where}{port} ssl http2;\n" for where in (("", "[::]:") if ipv6 else ("",)))
    # Ubuntu 24.04 ships nginx 1.24, which knows http2 only as a word of `listen`.
    text = _swap(text, r"^ *listen 443 ssl;\n *http2 on;\n", listen, "listen")
    text = _swap(text, r"^ *resolver 127\.0\.0\.11 [^;]*;\n", "", "resolver")
    text = _swap(text, r"/etc/nginx/certs/", f"{certs or f'{data}/certs'}/", "certificate")
    text = _swap(text, r"/var/log/nginx/", f"{data}/nginx/logs/", "access_log")
    text = _swap(text, r"http://frontend:2025", FRONTEND, "frontend")
    text = _swap(text, r"http://backend:4050", BACKEND, "backend")
    lines = []
    for line in text.splitlines():
        if not line.lstrip().startswith("#"):
            line = line.replace("${AUTH_PROXY_SECRET}", secret).replace("${CONSOLE_SERVER_NAME}", console)
            if _LEFT.search(line):
                raise ValueError(f"left over from Docker: {line.strip()[:80]}")
        lines.append(line)
        if re.match(r" *server_name ", line):
            lines.extend(PAGES.replace("@PAGES@", pages).splitlines())
    return "\n".join(lines) + "\n"


def _private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)


def write(out, *, source, template, snap, data, port, secret, ipv6, console, certs=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    common = {"port": port, "data": data, "secret": secret, "ipv6": ipv6, "certs": certs, "pages": f"{snap}/conf/pages"}
    _private(out / "dashboard.conf", server((Path(source) / "mini.conf").read_text(encoding="utf-8"), **common))
    _private(out / "console.conf", server((Path(source) / "zz-console.conf").read_text(encoding="utf-8"),
                                          console=console or UNUSED_NAME, **common))
    text = Path(template).read_text(encoding="utf-8")
    for mark, value in (("@SNAP@", snap), ("@D@", data), ("@OUT@", str(out))):
        text = text.replace(mark, str(value))
    _private(out / "nginx.conf", text)


def certificate(certs, host, console, openssl="openssl"):
    """Self-signed for the names people open, made again only when they change. Certificates of the
    operator's own (certs/custom) are never touched."""
    certs = Path(certs)
    certs.mkdir(parents=True, exist_ok=True)
    names = " ".join(filter(None, (host, console)))
    stamp = certs / ".host"
    if (certs / "custom").exists():
        return False
    if (certs / "server.crt").is_file() and (certs / "server.crt").stat().st_size and stamp.is_file() and stamp.read_text().strip() == names:
        return False
    kind = "IP" if ":" in host or re.fullmatch(r"[0-9.]+", host) else "DNS"
    san = [f"{kind}:{host}", *([f"DNS:{console}"] if console else []), "DNS:localhost", "IP:127.0.0.1"]
    # A common name holds 64 characters at most; browsers read the alternative names only.
    subject = host if len(host) <= 64 else "Orcastra Mini"
    fresh = {name: certs / f"{name}.new" for name in ("server.key", "server.crt")}
    done = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825", "-subj", f"/CN={subject}",
                           "-addext", "subjectAltName=" + ",".join(san), "-keyout", str(fresh["server.key"]),
                           "-out", str(fresh["server.crt"])], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise ValueError(f"openssl could not make a certificate for {host}: {done.stderr.strip()[-300:]}")
    fresh["server.key"].chmod(0o600)
    for name, path in fresh.items():
        path.replace(certs / name)
    stamp.write_text(names)
    return True


def main(argv):
    out, certs, host, port, console = argv
    snap, data = os.environ["SNAP"], os.environ["SNAP_COMMON"]
    os.umask(0o077)
    try:
        if certificate(certs, host, console, f"{snap}/usr/bin/openssl"):
            print(f"[orcastra:nginx] made a self-signed certificate for {host} {console}".rstrip(), file=sys.stderr)
        write(out, source=f"{snap}/conf/mini", template=f"{snap}/conf/nginx.conf.in", snap=snap, data=data, port=port,
              secret=os.environ["AUTH_PROXY_SECRET"], ipv6=address.ipv6_needed(host), console=console, certs=certs)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
