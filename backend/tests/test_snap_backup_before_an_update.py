"""The copy the snap makes before a new version touches the data, and the way back."""

import json
import tarfile

import pytest

from tests._snap_scripts import load

backups = load("backups")
OLD, NEW = "1.0.0", "1.1.0+snapabcdef12"


@pytest.fixture
def data(tmp_path, monkeypatch):
    """An install of 1.0.0. Everything belongs to the test's user, so nothing changes identity."""
    monkeypatch.setattr(backups, "AS_DAEMON", [])
    root = tmp_path / "common"
    for name in ("postgres/17/base", "openbao/data", "secrets", "certs", "config", "redis", "run", "uploads", "nginx/logs"):
        (root / name).mkdir(parents=True)
    (root / "postgres/17").chmod(0o700)
    fill(root, "old")
    (root / "orcastra.env").write_text(f"APP_VERSION={OLD}\nPOSTGRES_PASSWORD=pw\n")
    (root / "orcastra.env").chmod(0o600)
    (root / "uploads" / "big.iso").write_text("image")
    return root


def fill(root, text: str) -> None:
    for name in ("postgres/17/PG_VERSION", "postgres/17/base/1", "openbao/data/raft.db", "secrets/openbao-init.json",
                 "certs/server.crt", "config/node_metadata.json", "redis/dump.rdb"):
        (root / name).write_text(text)


def names(root):
    return sorted(p.name for p in (root / "backups").iterdir())


def test_the_backup_holds_what_the_update_can_change(data) -> None:
    made = backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    assert made.name == "before-1.1.0-20270101T000000Z" and made.stat().st_mode & 0o077 == 0
    about = json.loads((made / "manifest.json").read_text())
    assert (about["from_version"], about["to_version"]) == (OLD, NEW)
    with tarfile.open(made / "state.tar.gz") as tar:
        held = tar.getnames()
    assert {"orcastra.env", "secrets/openbao-init.json", "openbao/data/raft.db", "certs/server.crt", "config/node_metadata.json"} <= set(held)
    assert not any(n.startswith(("uploads", "run", "backups", "nginx", "redis")) for n in held)
    with tarfile.open(made / "postgres.tar.gz") as tar:
        assert "17/PG_VERSION" in tar.getnames()


def test_going_back_returns_the_old_data_and_keeps_the_new(data) -> None:
    backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    (data / ".version").write_text(NEW)
    fill(data, "new")
    (data / "postgres/17/base/2").write_text("a table the old version does not know")
    (data / "config" / "added.json").write_text("new")
    used, aside = backups.restore(data, backups.pick(data, None, NEW), stamp="20270102T000000Z")
    assert used.name == "before-1.1.0-20270101T000000Z" and aside.name == "replaced-1.1.0-20270102T000000Z"
    for name in ("postgres/17/PG_VERSION", "openbao/data/raft.db", "secrets/openbao-init.json", "certs/server.crt", "config/node_metadata.json"):
        assert (data / name).read_text() == "old", name
    assert not (data / "postgres/17/base/2").exists() and not (data / "config/added.json").exists()
    assert not (data / "redis/dump.rdb").exists(), "a cache of the newer version"
    assert (data / "uploads/big.iso").exists()
    assert (data / "orcastra.env").stat().st_mode & 0o777 == 0o600
    assert (data / "postgres/17").stat().st_mode & 0o777 == 0o700
    assert not [p for p in data.iterdir() if p.name.startswith(".restore")] and not list((data / "postgres").glob(".*"))
    # And forward again: what was replaced is a backup like any other.
    backups.restore(data, aside, stamp="20270103T000000Z")
    assert (data / "postgres/17/PG_VERSION").read_text() == "new" and (data / "postgres/17/base/2").exists()


def test_the_backup_of_the_old_version_outlives_later_ones(data) -> None:
    """Somebody who ran `snap revert` first updates again, which backs up the new data as well."""
    backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    (data / ".version").write_text(NEW)
    for day in range(2, 6):
        backups.create(data, to_version=NEW, stamp=f"2027010{day}T000000Z")
    assert names(data) == ["before-1.1.0-20270101T000000Z", "before-1.1.0-20270105T000000Z"]
    assert backups.pick(data, None, NEW).name == "before-1.1.0-20270101T000000Z"


def test_after_a_revert_the_data_of_the_version_reverted_to_is_taken(data) -> None:
    """Not the newest of another version, which is older still."""
    backups.create(data, to_version="1.1.1", stamp="20270101T000000Z")
    (data / ".version").write_text("1.1.1")
    backups.create(data, to_version="1.2.0", stamp="20270201T000000Z")
    (data / ".version").write_text("1.2.0")
    for runs in ("1.2.0", "1.1.1"):
        # Forward, then back: both times the data of 1.1.1 is what the operator is after.
        assert backups.pick(data, None, runs).name == "before-1.2.0-20270201T000000Z"


def test_once_the_data_is_back_the_next_one_further_back_is_offered(data) -> None:
    """1.1.1, 1.2.0, 1.3.0 and restored to 1.2.0. Going on to 1.1.1 from there needs its own data."""
    for old, new, stamp in (("1.1.1", "1.2.0", "20270101T000000Z"), ("1.2.0", "1.3.0", "20270201T000000Z")):
        (data / ".version").write_text(old)
        backups.create(data, to_version=new, stamp=stamp)
    (data / ".version").write_text("1.3.0")
    backups.restore(data, backups.pick(data, None, "1.2.0"), stamp="20270202T000000Z")
    assert backups.installed_version(data) == "1.2.0"
    assert backups.pick(data, None, "1.2.0").name == "before-1.2.0-20270101T000000Z"


def test_two_backups_stay(data) -> None:
    for number in range(1, 5):
        (data / ".version").write_text(f"1.{number}.0")
        backups.create(data, to_version=f"1.{number + 1}.0", stamp=f"2027010{number}T000000Z")
    assert names(data) == ["before-1.4.0-20270103T000000Z", "before-1.5.0-20270104T000000Z"]


def test_replaced_data_is_never_rotated_away(data) -> None:
    first = backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    for day in range(2, 6):
        backups.restore(data, first, stamp=f"2027010{day}T000000Z")
    assert len([n for n in names(data) if n.startswith("replaced-")]) == 4


def test_no_room_means_no_update_and_no_leftovers(data, monkeypatch) -> None:
    monkeypatch.setattr(backups, "free_bytes", lambda path: 10_000_000)
    with pytest.raises(backups.Refused, match="free"):
        backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    assert not (data / "backups").exists() or names(data) == []


def test_a_copy_that_breaks_half_way_leaves_nothing(data, monkeypatch) -> None:
    real = backups.subprocess.run

    def broken(cmd, *args, **kwargs):
        if "_pack" in cmd:
            return backups.subprocess.CompletedProcess(cmd, 1, b"", b"[Errno 28] No space left on device")
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(backups.subprocess, "run", broken)
    with pytest.raises(backups.Refused, match="No space left"):
        backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    assert names(data) == []


def everything(root) -> dict:
    kept = [p for p in root.rglob("*") if p.is_file() and "backups" not in p.parts and p.name != "dump.rdb"]
    return {str(p.relative_to(root)): p.read_text() for p in kept}


@pytest.mark.parametrize("breaks", ["certs", "config", ".old-", "17", "dump.rdb", ".version"])
def test_going_back_that_breaks_half_way_puts_everything_back(data, monkeypatch, breaks: str) -> None:
    """The operator reads "Nothing was changed" and the services start again, so it has to be true."""
    backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    fill(data, "new")
    (data / ".version").write_text(NEW)
    (data / "postgres/17/base/2").write_text("a table the old version does not know")
    before = everything(data)
    rename, run, armed = type(data).replace, backups._run, [True]

    def fails(*names) -> None:
        if armed and any(str(name).rsplit("/", 1)[-1].startswith(breaks) for name in names):
            armed.clear()
            raise OSError("the disk went away")

    def replace(self, target):
        if self.name != "snapshot" and "backups" not in self.parts and "backups" not in type(self)(target).parts:
            fails(target)
        return rename(self, target)

    def command(args, **files):
        if args[0] in ("/bin/mv", "/bin/rm"):
            fails(args[-1])
        return run(args, **files)

    monkeypatch.setattr(type(data), "replace", replace)
    monkeypatch.setattr(backups, "_run", command)
    with pytest.raises(OSError):
        backups.restore(data, backups.pick(data, None, NEW), stamp="20270102T000000Z")
    assert not armed, "the step this case breaks was never reached"
    assert everything(data) == before
    assert (data / "postgres/17").stat().st_mode & 0o777 == 0o700


def test_a_damaged_backup_is_refused_before_anything_moves(data) -> None:
    made = backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    fill(data, "new")
    with (made / "postgres.tar.gz").open("r+b") as fh:
        fh.seek(20)
        fh.write(b"\0\0\0\0")
    with pytest.raises(backups.Refused, match="damaged"):
        backups.restore(data, made, stamp="20270102T000000Z")
    assert (data / "postgres/17/PG_VERSION").read_text() == "new"
    assert names(data) == ["before-1.1.0-20270101T000000Z"]


def test_an_unfinished_backup_is_not_offered(data) -> None:
    (data / "backups" / "before-1.1.0-20270101T000000Z").mkdir(parents=True)
    assert backups.listed(data) == []
    with pytest.raises(backups.Refused, match="no backup"):
        backups.pick(data, None, NEW)


@pytest.mark.parametrize("name", ["../common", "before-9.9.9-20270101T000000Z", "/etc", ""])
def test_only_a_listed_backup_can_be_named(data, name: str) -> None:
    backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    with pytest.raises(backups.Refused):
        backups.pick(data, name, NEW)


def test_an_install_without_a_database_is_no_reason_to_stop(data) -> None:
    import shutil

    shutil.rmtree(data / "postgres/17")
    made = backups.create(data, to_version=NEW, stamp="20270101T000000Z")
    assert (made / "manifest.json").exists()
