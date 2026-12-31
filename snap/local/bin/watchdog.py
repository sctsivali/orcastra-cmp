"""The snap's own repairs, for what `restart-condition` never sees.

Every pass, from the first one:
  - a restored snapshot: the data folder was replaced under the running services, which go on with
    the deleted one, so all of them restart on the restored data
  - the address: nginx, frontend and backend restart when the address they started with is no longer
    the one people open, and has settled
  - OpenBao: it comes back sealed after a crash; the stored key opens it again. With the key moved
    off the host it stays sealed, for an Administrator to unseal from Host Health
  - the certificate the snap made for itself: made again in its last month, and nginx reads it without
    dropping a connection
  - the access log: at most KEEP files of LOG_LIMIT bytes
After the first start has had its time, a backend or frontend that fails five health checks in a row
restarts: a process that hangs never exits.
"""

import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import address
import bao_bootstrap
import edge
import internal

UNITS = ("postgres", "redis", "openbao", "backend", "frontend", "nginx")
WITH_ADDRESS = ("backend", "frontend", "nginx")
HEALTH = {"backend": f"{internal.BACKEND_URL}/health", "frontend": f"{internal.FRONTEND_URL}/healthz"}
INTERVAL = 15
SETTLED = 3  # passes an address has to stay the same
FAILURES = 5
FIRST_START, AFTER_RESTART = 300, 120  # seconds without health checks
CERTIFICATE_EVERY = 3600
LOG_LIMIT, KEEP = 50 * 1024 * 1024, 5  # as Docker's json-file driver on a Docker Mini


def log(message):
    print(f"[orcastra:watchdog] {message}", file=sys.stderr, flush=True)


def rotate(path, limit=LOG_LIMIT, keep=KEEP):
    """Cut a log past its limit. nginx appends, so it goes on in the emptied file. Only the end of the
    file is kept, because a log that grew for months would not fit on the disk twice."""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return
    if size <= limit:
        return
    older = [path.with_name(f"{path.name}.{number}") for number in range(1, keep)]
    fresh = path.with_name(f"{path.name}.new")
    fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with path.open("rb") as source, os.fdopen(fd, "wb") as target:
        source.seek(size - limit)
        left = limit
        while left and (block := source.read(min(left, 1 << 20))):
            target.write(block)
            left -= len(block)
    for newer, old in zip(reversed(older[:-1]), reversed(older[1:])):
        if newer.exists():
            newer.replace(old)
    fresh.replace(older[0])
    os.truncate(path, 0)


class Watchdog:
    def __init__(self, *, data, restart, health, seal, url, clock=time.monotonic, renew=lambda: False, reload=lambda: None):
        self.data, self.health, self.seal, self.url, self.clock = Path(data), health, seal, url, clock
        self._restart, self._renew, self._reload = restart, renew, reload
        self._certificate_from, self._renewed = clock(), False
        self._said = {}
        self._replaced = 0
        self._wanted, self._wanted_for = None, 0
        self._failed = dict.fromkeys(HEALTH, 0)
        self._health_from = dict.fromkeys(HEALTH, clock() + FIRST_START)

    def say(self, topic, message):
        """Once per change, not once per pass."""
        if self._said.get(topic) != message:
            self._said[topic] = message
            if message:
                log(message)

    def restart(self, units, reason):
        log(f"{reason}; restarting {', '.join(units)}")
        if not self._restart(list(units)):
            log("the restart failed; trying again on a later pass")
        for unit in HEALTH:
            if unit in units:
                self._failed[unit] = 0
                self._health_from[unit] = self.clock() + AFTER_RESTART

    def _started_with(self, unit):
        """(data folder, URL) a launcher noted when it started; the URL is `-` until it knows it."""
        try:
            folder, url = (self.data / "run" / f"{unit}.state").read_text().split()
            return folder, url
        except (OSError, ValueError):
            return None, "-"

    def restored(self):
        now = str(self.data.stat().st_ino)
        if all(self._started_with(unit)[0] == now for unit in UNITS):
            self._replaced = 0
            return False
        self._replaced += 1
        if self._replaced >= 2:
            self._replaced = 0
            self.restart(UNITS, "the data folder was replaced (snap restore)")
        return True

    def moved(self):
        wanted = self.url()
        late = [unit for unit in WITH_ADDRESS if self._started_with(unit)[1] not in ("-", wanted)]
        self._wanted_for = self._wanted_for + 1 if late and wanted == self._wanted else 1 if late else 0
        self._wanted = wanted
        if self._wanted_for >= SETTLED:
            self._wanted_for = 0
            self.restart(late, f"the dashboard's address is now {wanted}")

    def sealed(self):
        state = self.seal()
        if state == "unsealed":
            log("OpenBao was sealed; unsealed it with the stored key")
        self.say("seal", "OpenBao is sealed and the stored key is not here or does not open it; "
                         "unseal it from Host Health" if state == "sealed" else "")

    def hangs(self):
        for unit in HEALTH:
            if self.clock() < self._health_from[unit]:
                continue
            self._failed[unit] = 0 if self.health(unit) else self._failed[unit] + 1
            if self._failed[unit] >= FAILURES:
                self.restart([unit], f"{unit} failed {FAILURES} health checks in a row")

    def certificate(self):
        if self.clock() >= self._certificate_from:
            self._certificate_from = self.clock() + CERTIFICATE_EVERY
            self._renewed = self._renew() or self._renewed
        if self._renewed:
            self._reload()
            self._renewed = False
            log("renewed the server certificate before it ends")

    def logs(self):
        rotate(self.data / "nginx" / "logs" / "access.log")

    def check(self):
        for step in (self.restored, self.moved, self.sealed, self.hangs, self.certificate, self.logs):
            try:
                if step() is True:
                    return  # nothing below means anything on a folder that is about to change
                self.say(step.__name__, "")
            except Exception as exc:  # one broken step must not stop the others
                self.say(step.__name__, f"{step.__name__}: {type(exc).__name__}: {exc}")


def _snapctl_restart(units):
    return subprocess.run(["snapctl", "restart", *(f"{os.environ['SNAP_INSTANCE_NAME']}.{unit}" for unit in units)]).returncode == 0


def _answers(unit):
    try:
        with urllib.request.urlopen(HEALTH[unit], timeout=3) as answer:
            return answer.status == 200
    except (OSError, ValueError):
        return False


def _nginx_reads_again(data):
    os.kill(int((data / "run" / "nginx.pid").read_text()), signal.SIGHUP)


def main():
    data = Path(os.environ["SNAP_COMMON"])
    dog = Watchdog(data=data, restart=_snapctl_restart, health=_answers, seal=bao_bootstrap.unseal_if_sealed,
                   url=lambda: address.current_pair(data, save=True, settled=True)[1],
                   renew=lambda: edge.renew(data / "certs", f"{os.environ['SNAP']}/usr/bin/openssl"),
                   reload=lambda: _nginx_reads_again(data))
    while True:
        time.sleep(INTERVAL)
        dog.check()


if __name__ == "__main__":
    main()
