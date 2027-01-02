"""The copy the snap makes before a new version touches the data, and the way back to it.

    backups.py create            before an update (the post-refresh hook, while every service is stopped)
    backups.py list
    backups.py pick [NAME]       NAME|VERSION of the one that restore would use
    backups.py restore [NAME]    put a backup back; what it replaces is kept as another backup

`snap revert` returns the program and not $SNAP_COMMON, and an older version cannot run on a database
a newer one migrated. A backup holds everything an update may change: the database, OpenBao, the
secrets and settings, the certificates and config/. Uploaded images and Redis (a cache) are left out.

PostgreSQL's files belong to snap_daemon, and root inside a snap may not read them, so a copy of this
program packs and unpacks them as that user. Not with tar: the sandbox refuses the system call GNU tar
opens a file in a subfolder with (openat2).
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

STATE = ("orcastra.env", "secrets", "openbao", "certs", "config", ".imported", ".import-half")
DATABASE = "postgres/17"
AS_DAEMON = [f"{os.environ.get('SNAP', '')}/usr/bin/setpriv", "--clear-groups", "--reuid", "snap_daemon", "--regid", "snap_daemon", "--"]
PACK, UNPACK = ([sys.executable, os.path.abspath(__file__), step] for step in ("_pack", "_unpack"))
KEPT_VERSIONS = 2
ROOM_LEFT = 300 * 1024 * 1024  # for the migration that follows


class Refused(Exception):
    """Nothing was changed, and the message says why."""


def free_bytes(path):
    found = os.statvfs(path)
    return found.f_bavail * found.f_frsize


def installed_version(data):
    """The version that last ran on this data. 1.0.0 wrote it only into its settings file."""
    try:
        return (data / ".version").read_text().strip()
    except OSError:
        pass
    try:
        lines = (data / "orcastra.env").read_text().splitlines()
        return next(line.split("=", 1)[1] for line in lines if line.startswith("APP_VERSION="))
    except (OSError, StopIteration):
        return "unknown"


def _run(command, **files):
    done = subprocess.run(command, stderr=subprocess.PIPE, **files)
    if done.returncode != 0:
        raise Refused((done.stderr or b"").decode(errors="replace").strip()[-300:] or f"{command[-1]} failed")
    return done


def _pack(folder, entries):
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz", compresslevel=1) as archive:
        for entry in entries:
            archive.add(os.path.join(folder, entry), arcname=entry)
    sys.stdout.buffer.flush()


def _unpack(folder):
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
        archive.extractall(folder, filter="tar")


def _sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _has_database(data):
    return subprocess.run([*AS_DAEMON, "/usr/bin/test", "-s", str(data / DATABASE / "PG_VERSION")]).returncode == 0


def _size(data, held):
    paths = [str(data / name) for name in held]
    total = int(_run(["/usr/bin/du", "-sbc", *paths], stdout=subprocess.PIPE).stdout.split()[-2]) if paths else 0
    if _has_database(data):
        total += int(_run([*AS_DAEMON, "/usr/bin/du", "-sb", str(data / DATABASE)], stdout=subprocess.PIPE).stdout.split()[0])
    return total


def _write(data, name, about):
    """One finished backup, or none: it gets its name only when it is complete."""
    folder = data / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    held = [entry for entry in STATE if (data / entry).exists()]
    # PostgreSQL's files shrink to well under a third.
    need, free = _size(data, held) // 3 + ROOM_LEFT, free_bytes(data)
    if free < need:
        raise Refused(f"the backup needs about {need // 1048576} MB free in {data} and {free // 1048576} MB is free")
    partial = folder / f".partial-{name}"
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(mode=0o700)
    try:
        archives = {}
        plan = [("state.tar.gz", [], data, held)]
        if _has_database(data):
            plan.append(("postgres.tar.gz", AS_DAEMON, data / "postgres", ["17"]))
        for archive, identity, start, entries in plan:
            fd = os.open(partial / archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                _run([*identity, *PACK, str(start), *entries], stdout=fh)
                fh.flush()
                os.fsync(fh.fileno())
            archives[archive] = _sha(partial / archive)
        (partial / "manifest.json").write_text(json.dumps({**about, "archives": archives}, indent=2) + "\n")
        partial.replace(folder / name)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return folder / name


def _about(backup):
    try:
        return json.loads((backup / "manifest.json").read_text())
    except (OSError, ValueError):
        return None


def listed(data):
    """Finished backups, oldest first, with what their manifest says."""
    folder = data / "backups"
    found = [(path, _about(path)) for path in folder.iterdir() if path.name[0] != "."] if folder.is_dir() else []
    return sorted(((path, about) for path, about in found if about), key=lambda pair: pair[0].name.rsplit("-", 1)[-1])


def _rotate(data):
    """The newest copy of each version's data, for the last two versions. Counting copies instead would
    lose the old version's data to somebody who reverts and updates a few times. What a restore
    replaced is the operator's to delete."""
    newest = {about["from_version"]: path for path, about in listed(data) if path.name.startswith("before-")}
    keep = sorted(newest.values(), key=lambda path: path.name.rsplit("-", 1)[-1])[-KEPT_VERSIONS:]
    for path, _ in listed(data):
        if path.name.startswith("before-") and path not in keep:
            shutil.rmtree(path)


def create(data, *, to_version, stamp):
    version = installed_version(data)
    made = _write(data, f"before-{to_version.split('+')[0]}-{stamp}", {"from_version": version, "to_version": to_version, "created": stamp})
    _rotate(data)
    return made


def pick(data, name, version):
    """The backup called `name`, or the newest one whose data is not already this version's. After a
    revert the data is still the later version's, and then it is the one made when this version was left."""
    have = listed(data)
    if name is not None:
        chosen = [path for path, _ in have if path.name == name]
        if not chosen:
            raise Refused(f"there is no backup called {name!r} (see: sudo orcastra backups)")
        return chosen[0]
    before = [(path, about) for path, about in have if path.name.startswith("before-")]
    if not before:
        raise Refused("there is no backup here yet; the snap makes one before each update")
    own = [path for path, about in before if about["from_version"] == version]
    if own and installed_version(data) != version:
        return own[-1]
    return ([path for path, about in before if about["from_version"] != version] or own)[-1]


def restore(data, backup, *, stamp):
    """Every service has to be stopped. Returns the backup used and the one made of what it replaced."""
    about = _about(backup)
    for archive, digest in about["archives"].items():
        if not (backup / archive).is_file() or _sha(backup / archive) != digest:
            raise Refused(f"{backup.name} is damaged: {archive} is not the file that was written")
    now = installed_version(data)
    aside = _write(data, f"replaced-{now.split('+')[0]}-{stamp}", {"from_version": now, "to_version": about["from_version"], "created": stamp})
    fresh, fresh_db, old_db = data / f".restore-{stamp}", data / "postgres" / f".restore-{stamp}", data / "postgres" / f".old-{stamp}"
    database, moved = "postgres.tar.gz" in about["archives"], []

    def rename(source, target, as_daemon):
        if as_daemon:
            _run([*AS_DAEMON, "/bin/mv", "-T", str(source), str(target)])
        else:
            source.replace(target)

    def move(source, target, as_daemon=False):
        rename(source, target, as_daemon)
        moved.append((source, target, as_daemon))

    def clear():
        shutil.rmtree(fresh, ignore_errors=True)
        subprocess.run([*AS_DAEMON, "/bin/rm", "-rf", str(fresh_db), str(old_db)])

    try:
        for part in ("new", "old"):
            (fresh / part).mkdir(parents=True, mode=0o700)
        with (backup / "state.tar.gz").open("rb") as fh:
            _run([*UNPACK, str(fresh / "new")], stdin=fh)
        (fresh / "new" / ".version").write_text(about["from_version"] + "\n")
        if database:
            _run([*AS_DAEMON, "/bin/mkdir", "-m", "700", str(fresh_db)])
            with (backup / "postgres.tar.gz").open("rb") as fh:
                _run([*AS_DAEMON, *UNPACK, str(fresh_db)], stdin=fh)
        for entry in (*STATE, ".version"):
            if (data / entry).exists():
                move(data / entry, fresh / "old" / entry)
            if (fresh / "new" / entry).exists():
                move(fresh / "new" / entry, data / entry)
        if database:
            if _has_database(data):
                move(data / DATABASE, old_db, as_daemon=True)
            move(fresh_db / "17", data / DATABASE, as_daemon=True)
        # A cache the other version filled.
        _run([*AS_DAEMON, "/bin/rm", "-f", str(data / "redis" / "dump.rdb")])
    except BaseException:
        # important: the folders `clear` deletes hold the live data until all of it is back in its place.
        for source, target, as_daemon in reversed(moved):
            rename(target, source, as_daemon)
        clear()
        raise
    clear()
    return backup, aside


def main(argv):
    if argv[:1] in (["_pack"], ["_unpack"]):
        try:
            _pack(argv[1], argv[2:]) if argv[0] == "_pack" else _unpack(argv[1])
        except (OSError, tarfile.TarError) as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    data, version = Path(os.environ["SNAP_COMMON"]), os.environ["SNAP_VERSION"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    os.umask(0o077)
    try:
        if argv[:1] == ["create"]:
            print(f"[orcastra:backup] {create(data, to_version=version, stamp=stamp)}", file=sys.stderr)
        elif argv[:1] == ["list"]:
            for path, about in listed(data):
                size = sum(entry.stat().st_size for entry in path.iterdir()) / 1048576
                print(f"  {path.name:<40} data of {about['from_version']:<24} {size:>8.1f} MB")
        elif argv[:1] == ["pick"]:
            chosen = pick(data, argv[1] if len(argv) > 1 else None, version)
            print(f"{chosen.name}|{_about(chosen)['from_version']}")
        elif argv[:1] == ["restore"]:
            used, aside = restore(data, pick(data, argv[1] if len(argv) > 1 else None, version), stamp=stamp)
            print(f"{used.name}|{_about(used)['from_version']}|{aside.name}")
        else:
            raise SystemExit(__doc__)
    except (Refused, OSError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
