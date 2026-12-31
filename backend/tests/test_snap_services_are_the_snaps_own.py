"""Where the snap's services listen, and what each of them is given."""

import errno
import os
import re
import socket
import subprocess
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
    (snap / "bin").mkdir(parents=True)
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


@pytest.mark.parametrize("name", ["run-postgres", "run-redis"])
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


def test_the_hooks_look_before_they_change_anything() -> None:
    for hook, first_change in (("post-refresh", "backups.py"), ("install", "mkdir")):
        text = (REPO / "snap" / "hooks" / hook).read_text()
        assert 0 < text.index("internal.py") < text.index(first_change), hook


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
