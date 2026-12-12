"""Phase 1: storage detection, selection and the overlap guard."""
import os
import sys

import pytest

from reclaim.core import devices as dv
from reclaim.core import fsutil
from reclaim.core.settings import Settings
from reclaim.core.sources import Source, make_source, validate_destination, validate_sources


# ----------------------------------------------------------------------------- fsutil
def test_human_size_and_duration():
    assert fsutil.human_size(0) == "0 B"
    assert fsutil.human_size(1023) == "1023 B"
    assert fsutil.human_size(1024) == "1.00 KB"
    assert fsutil.human_size(1536 * 1024 * 1024) == "1.50 GB"
    assert fsutil.human_size(250 * 1024 ** 3) == "250 GB"
    assert fsutil.human_duration(None) == "—"
    assert fsutil.human_duration(59) == "59s"
    assert fsutil.human_duration(125) == "2m 05s"
    assert fsutil.human_duration(3 * 3600 + 7 * 60) == "3h 07m"


def test_categories_and_names():
    assert fsutil.category_for_ext("JPG") == "Images"
    assert fsutil.category_for_ext("mkv") == "Videos"
    assert fsutil.category_for_ext("zzz") == "Other"
    assert fsutil.split_name("Report.FINAL.PDF") == ("Report.FINAL", "pdf")
    assert fsutil.split_name(".gitignore") == (".gitignore", "")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only expectation")
def test_fs_path_is_identity_off_windows(tmp_path):
    assert fsutil.fs_path(str(tmp_path)) == str(tmp_path)


def test_overlap_detection(tmp_path):
    a = tmp_path / "a"
    (a / "inner").mkdir(parents=True)
    b = tmp_path / "b"
    b.mkdir()
    sibling_prefix = tmp_path / "a2"  # shares a text prefix with "a" but is a different folder
    sibling_prefix.mkdir()
    assert fsutil.paths_overlap(str(a), str(a / "inner"))
    assert fsutil.paths_overlap(str(a / "inner"), str(a))
    assert fsutil.paths_overlap(str(a), str(a))
    assert not fsutil.paths_overlap(str(a), str(b))
    assert not fsutil.paths_overlap(str(a), str(sibling_prefix))


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_overlap_sees_through_symlinks(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link)
    assert fsutil.paths_overlap(str(real), str(link))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX system folder list")
def test_system_dir_rules_posix():
    assert fsutil.is_system_dir("/usr", "usr")
    assert not fsutil.is_system_dir("/home/me/usr", "usr")


# ----------------------------------------------------------------------------- devices
def test_detect_devices_reports_usable_entries():
    devices = dv.detect_devices()
    assert devices, "at least one storage device must be reported"
    for d in devices:
        assert d.name and d.mount and d.id
        assert d.total > 0
        assert 0 <= d.free <= d.total
        assert os.path.isdir(d.mount)
        assert 0.0 <= d.used_fraction <= 1.0
        assert d.kind in dv.KIND_LABELS


def test_device_for_path_picks_longest_mount(tmp_path):
    root = dv.Device(id="/", name="Root", mount=os.path.abspath(os.sep), total=100, free=50)
    inner = dv.Device(id=str(tmp_path), name="Inner", mount=str(tmp_path), total=10, free=5)
    found = dv.device_for_path(str(tmp_path / "sub" / "file.txt"), [root, inner])
    assert found is inner
    assert dv.device_for_path(str(tmp_path / "x"), [root]) is root
    assert dv.is_whole_device(str(tmp_path), inner)
    assert not dv.is_whole_device(str(tmp_path / "x"), inner)


def test_parse_mounts_unescapes_spaces_and_options():
    text = (
        "/dev/sdb1 /media/me/MY\\040STICK vfat rw,nosuid,uid=1000 0 0\n"
        "tmpfs /run tmpfs rw 0 0\n"
        "/dev/sda1 / ext4 ro,relatime 0 0\n"
        "garbage\n"
    )
    rows = dv.parse_mounts_text(text)
    assert rows[0][:3] == ("/dev/sdb1", "/media/me/MY STICK", "vfat")
    assert "rw" in rows[0][3]
    assert rows[2][3][0] == "ro"
    assert len(rows) == 3


def test_parse_powershell_output_shapes():
    one = '{"Letter":"E","Bus":"USB","Media":"Unspecified","Model":"SanDisk Ultra"}'
    many = '[{"Letter":"C","Bus":"NVMe","Media":"SSD","Model":"Samsung"},{"Letter":"d","Bus":"SATA","Media":"HDD","Model":"WD"}]'
    assert dv.parse_powershell_disks(one) == {"E": {"bus": "USB", "media": "Unspecified", "model": "SanDisk Ultra"}}
    parsed = dv.parse_powershell_disks(many)
    assert set(parsed) == {"C", "D"} and parsed["C"]["bus"] == "NVMe"
    assert dv.parse_powershell_disks("") == {}
    assert dv.parse_powershell_disks("not json") == {}


@pytest.mark.parametrize(
    "base,bus,media,model,expected",
    [
        ("internal", "NVMe", "SSD", "Samsung 980", "ssd"),
        ("internal", "SATA", "HDD", "WD Blue", "hdd"),
        ("removable", "USB", "Unspecified", "SanDisk Ultra", "usb"),
        ("internal", "USB", "HDD", "My Passport", "external-hdd"),
        ("internal", "USB", "SSD", "T7 Portable", "external-ssd"),
        ("removable", "USB", "Unspecified", "Generic SD Card Reader", "sd"),
        ("internal", "SD", "Unspecified", "", "sd"),
        ("network", "", "", "", "network"),
    ],
)
def test_windows_classification(base, bus, media, model, expected):
    assert dv.classify_windows(base, bus, media, model) == expected


def test_parse_macos_mount_lines():
    text = (
        "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
        "/dev/disk5s1 on /Volumes/BACKUP (exfat, local, nodev, nosuid, noowners)\n"
    )
    rows = dv.parse_macos_mount(text)
    assert rows[1][:2] == ("/dev/disk5s1", "/Volumes/BACKUP")
    assert "read-only" in rows[0][2]


def test_watcher_reports_connect_and_disconnect(monkeypatch):
    a = dv.Device(id="E:\\", name="USB (E:)", mount="/tmp", total=100, free=50)
    b = dv.Device(id="F:\\", name="SD (F:)", mount="/tmp", total=100, free=50)
    state = {"devices": [a]}
    monkeypatch.setattr(dv, "detect_devices", lambda enrich=False: list(state["devices"]))
    w = dv.DeviceWatcher()
    devices, added, removed, changed = w.poll()
    assert [d.id for d in added] == ["E:\\"] and not removed and changed
    _, added, removed, changed = w.poll()
    assert not added and not removed and not changed
    state["devices"] = [a, b]
    _, added, removed, changed = w.poll()
    assert [d.id for d in added] == ["F:\\"] and changed
    state["devices"] = [b]
    _, added, removed, changed = w.poll()
    assert [d.id for d in removed] == ["E:\\"] and changed


# ----------------------------------------------------------------------------- sources
def _dev():
    return [dv.Device(id="x", name="Disk", mount=os.path.abspath(os.sep), total=10**9, free=10**9 // 2)]


def test_valid_pair_has_no_blocking_problems(tmp_path):
    (tmp_path / "A").mkdir()
    (tmp_path / "B").mkdir()
    devs = _dev()
    problems = validate_sources(make_source(str(tmp_path / "A"), devs), make_source(str(tmp_path / "B"), devs))
    assert not any(p.blocking for p in problems)


def test_identical_nested_and_missing_sources_are_rejected(tmp_path):
    (tmp_path / "A" / "inner").mkdir(parents=True)
    (tmp_path / "B").mkdir()
    devs = _dev()
    a = make_source(str(tmp_path / "A"), devs)
    assert any(p.blocking for p in validate_sources(a, make_source(str(tmp_path / "A"), devs)))
    assert any(p.blocking for p in validate_sources(a, make_source(str(tmp_path / "A" / "inner"), devs)))
    assert any(p.blocking for p in validate_sources(a, None))
    ghost = Source(path=str(tmp_path / "gone"))
    assert any("no longer exists" in p.message for p in validate_sources(a, ghost))


def test_destination_may_not_overlap_sources(tmp_path):
    (tmp_path / "A").mkdir()
    (tmp_path / "B").mkdir()
    (tmp_path / "out").mkdir()
    devs = _dev()
    srcs = [make_source(str(tmp_path / "A"), devs), make_source(str(tmp_path / "B"), devs)]
    assert not validate_destination(str(tmp_path / "out"), srcs, devs)
    assert not validate_destination(str(tmp_path / "new" / "deep"), srcs, devs)  # created later
    assert validate_destination(str(tmp_path / "A" / "sub"), srcs, devs)[0].blocking  # inside A
    assert validate_destination(str(tmp_path), srcs, devs)[0].blocking  # contains both sources
    assert validate_destination("", srcs, devs)[0].blocking


def test_destination_space_check(tmp_path):
    (tmp_path / "A").mkdir()
    (tmp_path / "B").mkdir()
    devs = _dev()
    srcs = [make_source(str(tmp_path / "A"), devs), make_source(str(tmp_path / "B"), devs)]
    problems = validate_destination(str(tmp_path / "out"), srcs, devs, bytes_needed=10 ** 18)
    assert problems and "Not enough space" in problems[0].message


# ----------------------------------------------------------------------------- settings
def test_settings_roundtrip_and_old_motion_value(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"motion": "off", "theme": "dark", "bogus": 1}', encoding="utf-8")
    s = Settings(path)
    assert s.get("motion") == "slide"  # "off" from an older build falls back
    assert s.get("theme") == "dark"
    assert s.get("bogus") is None
    seen = []
    s.on_change(lambda k, v: seen.append((k, v)))
    s.set("min_size_bytes", 5)
    assert Settings(path).get("min_size_bytes") == 5
    assert seen == [("min_size_bytes", 5)]
    assert 2 <= s.hash_threads() <= 4
