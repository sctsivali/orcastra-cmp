"""Where the snap's services listen, and what each of them is given."""

import errno
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests._snap_scripts import BIN, REPO, load

ENV = {
    "POSTGRES_USER": "orcastra", "POSTGRES_DB": "orcastra", "POSTGRES_PASSWORD": "pg-secret",
    "DATABASE_URL": "postgresql+asyncpg://orcastra:pg-secret@127.0.0.1:54329/orcastra",
    "SECRET_KEY": "app-secret", "VAULT_TOKEN": "vault-secret", "REDIS_PASSWORD": "redis-secret",
}


@pytest.fixture
def shell(tmp_path):
    """Run a line of shell after common.sh, with a snap folder of its own."""
    snap, data = tmp_path / "snap", tmp_path / "common"
    for folder in ("bin", "usr/bin"):
        (snap / folder).mkdir(parents=True)
    (snap / "usr" / "bin" / "flock").symlink_to(shutil.which("flock"))
    data.mkdir()
    (snap / "bin" / "common.sh").write_text((BIN / "common.sh").read_text())
    (data / "orcastra.env").write_text("".join(f"{k}={v}\n" for k, v in ENV.items()))

    def run(line: str) -> str:
        env = {"PATH": os.environ["PATH"], "SNAP": str(snap), "SNAP_COMMON": str(data), "SNAP_INSTANCE_NAME": "orcastra",
               "SNAP_VERSION": "9.9.9+snapdeadbeef", "SNAP_REVISION": "x1", "SNAP_DATA": str(data)}
        done = subprocess.run(["bash", "-c", f'. "$SNAP/bin/common.sh"; {line}'], env=env, capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return done.stdout

    run.data = data
    return run


def test_the_shell_and_python_agree_on_the_ports(shell) -> None:
    internal = load("internal")
    assert shell('echo "$BAO_PORT $BAO_CLUSTER_PORT $BACKEND_PORT $FRONTEND_PORT"').split() == [str(port) for port in internal.PORTS]


def test_only_root_can_listen_where_a_service_listens() -> None:
    assert all(0 < port < 512 for port in load("internal").PORTS), "1024 and up is open to everybody, 512 to 1023 to NFS and rpc"


def test_no_script_names_a_port_by_number() -> None:
    allowed = {"internal.py", "common.sh"}
    for path in [*BIN.iterdir(), *(REPO / "snap" / "hooks").iterdir()]:
        if path.is_file() and path.name not in allowed:
            assert not re.search(r"127\.0\.0\.1:\d|\b(?:14050|12025|63799|18200|18201|334|335|336|337)\b", path.read_text()), path.name


def test_the_database_and_redis_are_reached_through_the_closed_folder(shell) -> None:
    out = shell('load_env; backend_env; echo "$DATABASE_URL"; echo "$REDIS_URL"')
    database, redis = out.split()
    folder = f"{shell.data}/run/sock"
    engine = create_async_engine(database)
    _, how = engine.dialect.create_connect_args(engine.url)
    assert (how["host"], how["port"], how["user"], how["password"], how["database"]) == (folder, 54329, "orcastra", "pg-secret", "orcastra")
    assert redis == f"unix://:redis-secret@{folder}/redis.sock?db=0"


def test_a_database_somebody_chose_is_left_alone(shell) -> None:
    own = "postgresql+asyncpg://me:pw@db.example.com:5432/orcastra"
    env = shell.data / "orcastra.env"
    env.write_text(env.read_text().replace(ENV["DATABASE_URL"], own))
    assert make_url(shell('load_env; backend_env; echo "$DATABASE_URL"').strip()) == make_url(own)


def test_a_service_that_is_not_root_gets_what_it_needs_and_nothing_in_its_environment(shell) -> None:
    out = shell('pick_env POSTGRES_USER REDIS_PASSWORD; echo "$POSTGRES_USER $REDIS_PASSWORD"; echo "[${SECRET_KEY:-}]"; env')
    first, second, *environment = out.splitlines()
    assert first == "orcastra redis-secret" and second == "[]"
    assert not any("secret" in line for line in environment)


def test_a_missing_value_stops_the_service(shell) -> None:
    assert "stopped" in shell('(pick_env NOT_THERE && echo went-on) || echo stopped')


@pytest.mark.parametrize("name", ["run-postgres", "run-redis", "run-nginx"])
def test_the_launchers_of_those_do_not_load_every_secret(name: str) -> None:
    code = [line for line in (BIN / name).read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not any(re.search(r"\bload_env\b", line) for line in code)


def test_an_internal_port_another_program_holds_is_named(monkeypatch, capsys) -> None:
    internal = load("internal")
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        held = other.getsockname()[1]
        monkeypatch.setattr(internal, "PORTS", (held,))
        assert internal.main() == 1
        assert f"port {held}" in capsys.readouterr().err
    assert internal.main() == 0


@pytest.mark.parametrize("answer, exposed", [(errno.EACCES, False), (errno.EPERM, False), (errno.EADDRINUSE, True), (None, True)])
def test_a_host_that_lets_everybody_listen_there_is_noticed(monkeypatch, answer, exposed: bool) -> None:
    """Asked as a user that is not root. The kernel judges the right to a port before it looks who holds it."""
    internal = load("internal")

    class Probe(socket.socket):
        def bind(self, _address) -> None:
            if answer:
                raise OSError(answer, os.strerror(answer))

    monkeypatch.setattr(internal.socket, "socket", Probe)
    assert internal.exposed() is exposed
    assert internal.main("exposed") == (0 if exposed else 1)


def test_an_update_waits_for_no_port_every_user_can_take(monkeypatch) -> None:
    """Somebody who listens on the dashboard's own port must not be able to keep a security update away."""
    hook = (REPO / "snap" / "hooks" / "post-refresh").read_text()
    assert re.search(r'internal\.py" 2>&1', hook)
    address, internal = load("address"), load("internal")
    with socket.socket(socket.AF_INET6) as other:
        other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        other.bind(("::1", 0))
        other.listen()
        held = other.getsockname()[1]
        assert address.listens_on_ipv6(str(held)) is False, "nginx starts on IPv4, and status says why"
        assert not internal.taken(held, (socket.AF_INET,))
    assert address.listens_on_ipv6(str(held)) is True


ROOT = "" if os.geteuid() == 0 else "id() { echo 0; }; "
FRESH = ROOT + 'as_daemon() { "$@"; }; random_secret() { echo "fresh$RANDOM"; }; '


def value(text: str, name: str) -> str:
    return next(line.partition("=")[2] for line in text.splitlines() if line.startswith(f"{name}="))


def test_every_update_replaces_the_cache_and_the_secret_between_the_services(shell) -> None:
    """The version before can be 1.0.0, or have been it for a while after a revert."""
    env, dump = shell.data / "orcastra.env", shell.data / "redis" / "dump.rdb"
    env.write_text(env.read_text() + "AUTH_PROXY_SECRET=known\n")
    dump.parent.mkdir()
    for _ in range(2):
        dump.write_text("cache")
        before = value(env.read_text(), "AUTH_PROXY_SECRET")
        after = shell(FRESH + 'replace_internals; cat "$ENV_FILE"')
        assert value(after, "AUTH_PROXY_SECRET") not in ("", before) and not dump.exists()
        assert value(after, "SECRET_KEY") == "app-secret" and value(after, "REDIS_PASSWORD") == "redis-secret"
    assert "\nreplace_internals\n" in (REPO / "snap" / "hooks" / "post-refresh").read_text()


def test_a_restored_snapshot_of_1_0_0_gets_a_secret_of_its_own(shell) -> None:
    env = shell.data / "orcastra.env"
    env.write_text(env.read_text().replace("REDIS_PASSWORD=redis-secret\n", "AUTH_PROXY_SECRET=known\n"))
    dump = shell.data / "redis" / "dump.rdb"
    dump.parent.mkdir()
    dump.write_text("cache")
    first = shell(FRESH + 'ensure_settings; cat "$ENV_FILE"')
    assert not dump.exists(), "and none of the cache every user of the host could write to"
    assert value(first, "AUTH_PROXY_SECRET") != "known" and value(first, "REDIS_PASSWORD").startswith("fresh")
    assert first.index("AUTH_PROXY_SECRET=") < first.index("REDIS_PASSWORD="), "whoever sees the second has the first"
    assert shell(FRESH + 'ensure_settings; cat "$ENV_FILE"') == first


def test_a_value_that_is_stored_is_on_no_command_line(shell, tmp_path) -> None:
    """Every user of the host can read the command line of every process."""
    seen, real = tmp_path / "seen", shutil.which("awk")
    fake = tmp_path / "snap" / "bin" / "awk"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >>"{seen}"\nexec {real} "$@"\n')
    fake.chmod(0o755)
    odd = r"s3cret\n&\\x"
    out = shell(f"""PATH="$SNAP/bin:$PATH"; set_env_value SECRET_KEY '{odd}'; cat "$ENV_FILE\"""")
    assert value(out, "SECRET_KEY") == odd
    assert seen.exists() and "s3cret" not in seen.read_text()


def test_redis_starts_after_a_start_that_was_cut_off() -> None:
    launcher = (BIN / "run-redis").read_text()
    assert launcher.index('rm -f "$conf.new"') < launcher.index('cat >"$conf.new"')


def test_the_hooks_look_before_they_change_anything() -> None:
    for hook, first_change in (("post-refresh", "backups.py"), ("install", "mkdir")):
        text = (REPO / "snap" / "hooks" / hook).read_text()
        assert 0 < text.index("internal.py") < text.index(first_change), hook


@pytest.fixture
def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.parametrize("before", ["nothing", "a restored snapshot", "a restored snapshot, its port taken", "an install the power cut off"])
def test_an_install_runs_its_hook_to_the_end(tmp_path, before: str, free_port: int) -> None:
    """Root in the snap may not change a folder of another user, nor that user one of root."""
    snap, data = tmp_path / "snap", tmp_path / "data"
    data.mkdir()
    restored, taken = before.startswith("a restored snapshot"), before.endswith("taken")
    for folder in ("postgres", "redis") if before != "nothing" else ():
        (data / folder).mkdir(mode=0o700)
        if restored:
            (data / folder / ".daemon").touch()
            (data / "orcastra.env").write_text("SECRET_KEY=of-the-snapshot\nREDIS_PASSWORD=kept\n")
    shutil.copytree(BIN, snap / "bin")
    (snap / "usr" / "bin").mkdir(parents=True)
    for tool in ("openssl", "flock"):
        (snap / "usr" / "bin" / tool).symlink_to(str(shutil.which(tool)))
    fakes = {
        snap / "bin" / "python3": f'case "$1" in */snap_settings.py) exec {sys.executable} "$@";; esac',
        snap / "bin" / "snapctl": (
            'case "$*" in "get https-port") echo ' + str(free_port) + ';; "get host") echo dashboard.example.com;; esac' if restored else "exit 0"
        ),
        snap / "bin" / "id": "echo 0",
        # chown USER:GROUP FOLDER... leaves a mark, and only a marked folder is the daemon's.
        snap / "bin" / "stat": 'for last; do :; done; [ -e "$last/.daemon" ] && echo snap_daemon || echo root',
        snap / "bin" / "chown": (
            'shift; for folder; do [ ! -e "$folder/.daemon" ] || { echo "Operation not permitted" >&2; exit 1; }; '
            'touch "$folder/.daemon"; done'
        ),
        snap / "bin" / "chmod": (
            'for last; do [ ! -e "$last/.daemon" ] || { echo "Operation not permitted" >&2; exit 1; }; done; '
            f'exec {shutil.which("chmod")} "$@"'
        ),
        snap / "usr" / "bin" / "setpriv": (
            'for last; do :; done; [ -e "$(dirname "$last")/.daemon" ] || { echo "$last: Permission denied" >&2; exit 1; }'
        ),
    }
    for path, body in fakes.items():
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)
    with socket.socket() as other:
        if taken:
            other.bind(("127.0.0.1", free_port))
            other.listen()
        done = subprocess.run(
            ["bash", str(REPO / "snap" / "hooks" / "install")], capture_output=True, text=True, timeout=30,
            env={"PATH": f"{snap}/bin:{os.environ['PATH']}", "SNAP": str(snap), "SNAP_COMMON": str(data)},
        )
    if taken:
        assert done.returncode != 0 and "another program" in done.stderr, done.stderr
        return
    assert done.returncode == 0, done.stderr
    env = (data / "orcastra.env").read_text()
    assert value(env, "REDIS_PASSWORD") and ("of-the-snapshot" in env) == restored
    # The last thing the hook writes: what nginx starts with, or the configure hook takes the port nginx
    # holds for another program's and the install is undone.
    assert (data / ".settings").read_text() == (f"dashboard.example.com|{free_port}|" if restored else "|6969|")
    assert all((data / folder / ".daemon").exists() for folder in ("postgres", "redis"))


@pytest.mark.parametrize("running, compared", [(True, "8443"), (False, "6969")])
def test_the_port_nginx_holds_is_not_taken_for_another_programs(tmp_path, running: bool, compared: str) -> None:
    """After a revert snapd has the old settings again, and `.settings` still has the new ones."""
    snap, data = tmp_path / "snap", tmp_path / "data"
    shutil.copytree(BIN, snap / "bin")
    (data / "run").mkdir(parents=True)
    (data / ".settings").write_text("|6969|")
    (data / "run" / "nginx.port").write_text("8443\n")
    if running:
        (data / "run" / "started").touch()
    fakes = {"python3": f'printf "%s\\n" "$@" >"{tmp_path}/asked"; exit 9', "id": "echo 0",
             "snapctl": '[ "$*" != "get https-port" ] || echo 9443'}
    for name, body in fakes.items():
        (snap / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
        (snap / "bin" / name).chmod(0o755)
    done = subprocess.run(
        ["bash", str(REPO / "snap" / "hooks" / "configure")], capture_output=True, text=True, timeout=30,
        env={"PATH": f"{snap}/bin:{os.environ['PATH']}", "SNAP": str(snap), "SNAP_COMMON": str(data)},
    )
    assert done.returncode == 9, done.stderr
    assert (tmp_path / "asked").read_text().split("\n")[1:6] == ["check", "", "9443", "", compared]


def test_a_database_of_a_later_version_is_refused_before_it_is_called_this_versions() -> None:
    text = (BIN / "run-backend").read_text()
    look, name, change = (text.index(part) for part in ("-m alembic current", '>"$D/.version"', "-m app.core.db_bootstrap"))
    assert look < name < change


def test_the_services_hand_their_folder_over_as_the_hook_does() -> None:
    for script, folder in (("run-postgres", "postgres"), ("run-redis", "redis")):
        assert f'daemon_folder "$D/{folder}"' in (BIN / script).read_text()


def test_client_keys_go_to_a_folder_nobody_can_have_made_before() -> None:
    launcher = (BIN / "run-backend").read_text()
    assert re.search(r'ORCASTRA_LXD_CERT_DIR="\$\(mktemp -d "/dev/shm/snap\.\$SNAP_INSTANCE_NAME\.lxd-certs\.X{6,}"\)"', launcher)
    assert "ORCASTRA_LXD_CERT_DIR" not in (BIN / "common.sh").read_text()


def test_no_password_is_on_a_command_line() -> None:
    for path in BIN.iterdir():
        if path.is_file():
            assert not re.search(r"pass(?:in|out)?[ =]\"?pass:", path.read_text()), path.name


def test_the_first_administrators_token_goes_only_to_the_server_with_our_key() -> None:
    command = (BIN / "orcastra").read_text()
    call = command[command.index("cert-bootstrap") - 400:command.index("cert-bootstrap") + 300]
    assert "--pinnedpubkey" in call


def test_the_folder_of_old_client_keys_goes_with_the_snap() -> None:
    assert re.search(r'rm -rf "/dev/shm/snap\.\$SNAP_INSTANCE_NAME\.lxd-certs"\*', (REPO / "snap" / "hooks" / "remove").read_text())


def test_nothing_waits_on_a_path_that_does_not_exist() -> None:
    for path in (Path(BIN / name) for name in ("run-backend", "orcastra")):
        assert "$PG_PORT" not in re.sub(r'-p "\$PG_PORT"', "", path.read_text()), path.name
