"""One pass of the snap's watchdog at a time, with the snap around it replaced."""

from typing import Any, List

import pytest

from tests._snap_scripts import load

watchdog = load("watchdog")
UNITS = watchdog.UNITS


class Host:
    """The parts of a host the watchdog looks at."""

    def __init__(self, data) -> None:
        self.data, self.now = data, 1000.0
        self.url = "https://10.0.0.5:6969"
        self.healthy = {"backend": True, "frontend": True}
        self.sealed, self.unseals = False, 0
        self.unseal_works = True
        self.restarts: List[tuple] = []
        (data / "run").mkdir(exist_ok=True)
        self.started(*UNITS)

    def started(self, *units: str) -> None:
        for unit in units:
            (self.data / "run" / f"{unit}.state").write_text(f"{self.data.stat().st_ino} {self.url}\n")

    def restart(self, units: List[str]) -> bool:
        self.restarts.append(tuple(units))
        (self.data / "run").mkdir(exist_ok=True)
        self.started(*units)
        return True

    def health(self, unit: str) -> bool:
        return self.healthy[unit]

    def seal(self) -> str:
        if self.sealed and self.unseal_works:
            self.sealed, self.unseals = False, self.unseals + 1
            return "unsealed"
        return "sealed" if self.sealed else "open"


@pytest.fixture
def host(tmp_path) -> Host:
    data = tmp_path / "common"
    data.mkdir()
    return Host(data)


def passes(host: Host, dog: Any, count: int) -> None:
    for _ in range(count):
        dog.check()
        host.now += watchdog.INTERVAL


def make(host: Host) -> Any:
    return watchdog.Watchdog(data=host.data, restart=host.restart, health=host.health, seal=host.seal,
                             url=lambda: host.url, clock=lambda: host.now)


def test_a_healthy_dashboard_is_left_alone(host: Host) -> None:
    passes(host, make(host), 40)
    assert host.restarts == []


def test_a_changed_address_restarts_what_carries_it_once(host: Host) -> None:
    dog = make(host)
    host.url = "https://10.0.0.9:6969"
    passes(host, dog, 2)
    assert host.restarts == [], "an address that is only passing through"
    passes(host, dog, 30)
    assert host.restarts == [("backend", "frontend", "nginx")]
    assert host.now - 1000 >= 60


def test_it_does_not_wait_five_minutes_for_the_network(host: Host) -> None:
    host.url = "https://127.0.0.1:6969"
    host.started("backend", "frontend", "nginx")
    host.url = "https://10.0.0.5:6969"
    start = host.now
    dog = make(host)
    while not host.restarts:
        passes(host, dog, 1)
    assert host.now - start <= 60


def test_an_address_that_flaps_restarts_nothing(host: Host) -> None:
    dog = make(host)
    for turn in range(20):
        host.url = f"https://10.0.0.{turn % 2 + 8}:6969"
        passes(host, dog, 1)
    assert host.restarts == []


def test_a_restored_snapshot_restarts_everything_on_it(host: Host, tmp_path) -> None:
    dog = make(host)
    passes(host, dog, 1)
    host.data.rename(tmp_path / "old")  # what `snap restore` does under running services
    host.data.mkdir()
    passes(host, dog, 3)
    assert host.restarts == [tuple(UNITS)]
    passes(host, dog, 10)
    assert len(host.restarts) == 1


def test_a_crashed_openbao_is_unsealed_and_nothing_restarted(host: Host) -> None:
    dog = make(host)
    host.sealed = True
    passes(host, dog, 1)
    assert (host.sealed, host.unseals, host.restarts) == (False, 1, [])


def test_an_openbao_that_cannot_be_unsealed_is_said_once(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    """The key was moved off the host on purpose, so it stays sealed and the log stays readable."""
    dog = make(host)
    host.sealed, host.unseal_works = True, False
    passes(host, dog, 20)
    assert host.sealed and capsys.readouterr().err.count("sealed") == 1


@pytest.mark.parametrize("unit", ["backend", "frontend"])
def test_a_service_that_hangs_is_restarted_after_five_checks(host: Host, unit: str) -> None:
    dog = make(host)
    host.now += watchdog.FIRST_START
    host.healthy[unit] = False
    passes(host, dog, 4)
    assert host.restarts == []
    passes(host, dog, 1)
    assert host.restarts == [(unit,)]
    passes(host, dog, 5)
    assert len(host.restarts) == 1, "it gets time to start"


def test_the_first_start_may_take_five_minutes(host: Host) -> None:
    host.healthy = {"backend": False, "frontend": False}
    dog = make(host)
    passes(host, dog, int(watchdog.FIRST_START / watchdog.INTERVAL))
    assert host.restarts == []


def test_one_failing_check_does_not_stop_the_others(host: Host, capsys: pytest.CaptureFixture[str]) -> None:
    dog = watchdog.Watchdog(data=host.data, restart=host.restart, health=host.health, seal=lambda: 1 / 0,
                            url=lambda: host.url, clock=lambda: host.now)
    host.url = "https://10.0.0.9:6969"
    passes(host, dog, 6)
    assert host.restarts and "ZeroDivisionError" in capsys.readouterr().err


def test_the_access_log_stays_bounded(tmp_path) -> None:
    log = tmp_path / "access.log"
    limit = 1000
    for turn in range(8):
        with log.open("ab") as fh:  # nginx appends too
            fh.write(b"%d" % turn * (limit + 1))
        watchdog.rotate(log, limit=limit, keep=5)
        assert log.stat().st_size == 0
    kept = sorted(p.name for p in tmp_path.iterdir())
    assert kept == ["access.log", "access.log.1", "access.log.2", "access.log.3", "access.log.4"]
    assert (tmp_path / "access.log.1").read_bytes()[:1] == b"7" and (tmp_path / "access.log.4").read_bytes()[:1] == b"4"
    assert all(p.stat().st_size <= limit and p.stat().st_mode & 0o077 == 0 for p in tmp_path.glob("access.log.*"))


def test_a_small_or_missing_log_is_left_alone(tmp_path) -> None:
    log = tmp_path / "access.log"
    watchdog.rotate(log, limit=1000, keep=5)
    log.write_bytes(b"x" * 1000)
    watchdog.rotate(log, limit=1000, keep=5)
    assert [p.name for p in tmp_path.iterdir()] == ["access.log"] and log.stat().st_size == 1000


def test_the_huge_log_1_0_0_left_is_cut_to_its_end(tmp_path) -> None:
    log = tmp_path / "access.log"
    log.write_bytes(b"old\n" * 5000 + b"new\n")
    watchdog.rotate(log, limit=1000, keep=5)
    assert (tmp_path / "access.log.1").stat().st_size == 1000 and (tmp_path / "access.log.1").read_bytes().endswith(b"new\n")


def test_a_renewed_certificate_is_served_without_a_restart(host: Host) -> None:
    asked: List[float] = []
    host.renewed = False

    def renew() -> bool:
        asked.append(host.now)
        return host.renewed

    dog = watchdog.Watchdog(data=host.data, restart=host.restart, health=host.health, seal=host.seal, url=lambda: host.url,
                            clock=lambda: host.now, renew=renew, reload=lambda: host.reloads.append(host.now))
    host.reloads = []
    passes(host, dog, 3)
    assert len(asked) == 1, "looked at on the first pass, then once an hour"
    host.renewed = True
    host.now += 3600
    passes(host, dog, 2)
    assert len(asked) == 2 and len(host.reloads) == 1
    assert host.restarts == []


def test_a_reload_that_fails_is_tried_again(host: Host) -> None:
    answers = [OSError("no such process"), None]

    def reload() -> None:
        answer = answers.pop(0)
        if answer:
            raise answer

    made = [True, False, False]
    dog = watchdog.Watchdog(data=host.data, restart=host.restart, health=host.health, seal=host.seal, url=lambda: host.url,
                            clock=lambda: host.now, renew=lambda: made.pop(0), reload=reload)
    passes(host, dog, 2)
    assert answers == []
