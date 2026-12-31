"""Dashboard Host and Host Health where a sandbox hides the mount table.

A strictly confined snap may not read /proc/<pid>/mounts, so psutil raises before it returns one disk.
The page then shows the filesystems the deployment names, and everything else it could read.
"""

import pytest

from app.services import system_resources


@pytest.fixture
def closed(monkeypatch, tmp_path):
    def refuse(**_kwargs):
        raise PermissionError(13, "Permission denied", "/proc/1/mounts")

    monkeypatch.setattr(system_resources.psutil, "disk_partitions", refuse)
    monkeypatch.setenv("ORCASTRA_HOST_DISK_PATHS", f"{tmp_path}:{tmp_path}/missing:{tmp_path}")
    return tmp_path


def test_the_panel_shows_the_named_filesystem_once(closed) -> None:
    usage = system_resources.collect_resource_usage()
    assert [disk.mountpoint for disk in usage.disks] == [str(closed)]
    assert usage.disks[0].total > 0 and usage.disks[0].used + usage.disks[0].free > 0
    assert [fs.mountpoints for fs in usage.host.filesystems] == [[str(closed)]]
    assert usage.memory.total > 0


def test_without_a_named_path_there_is_no_disk_and_still_a_page(closed, monkeypatch) -> None:
    monkeypatch.delenv("ORCASTRA_HOST_DISK_PATHS")
    usage = system_resources.collect_resource_usage()
    assert usage.disks == [] and usage.host.filesystems == [] and usage.memory.total > 0


def test_a_readable_mount_table_is_not_replaced(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ORCASTRA_HOST_DISK_PATHS", str(tmp_path))
    usage = system_resources.collect_resource_usage()
    assert all(str(tmp_path) not in disk.mountpoint for disk in usage.disks)
