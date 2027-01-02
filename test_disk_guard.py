import json
from pathlib import Path
from types import SimpleNamespace
from threading import Event, Timer

import pytest

import disk_guard as disk
from capture import Capture
from night import run
from recorder import Recorder
from symbols import Point


@pytest.fixture
def usage(monkeypatch):
    usage = SimpleNamespace(free=1000 * disk.MIB, now=0)
    monkeypatch.setattr(disk, "time", SimpleNamespace(monotonic=lambda: usage.now))
    monkeypatch.setattr(disk, "shutil", SimpleNamespace(disk_usage=lambda _: usage))
    return usage


def test_preflight_respects_limit_and_preserves_sessions(tmp_path, usage):
    previous = tmp_path / "previous.txt"
    previous.write_text("test")
    usage.free = 32 * disk.MIB
    with pytest.raises(disk.DiskStop, match="32 МиБ"):
        Recorder(tmp_path, [""], config={"enabled": False, disk.KEY: 32})
    assert previous.read_text() == "test"
    assert not list(tmp_path.glob("*/variables.txt"))
    assert next(tmp_path.glob("*/disk_stop.txt")).exists()
    assert disk.reserve_mib("broken") == disk.DEFAULT


def test_stop_before_large_write_and_preserve_rows(tmp_path, usage):
    log = Recorder(tmp_path, [""])
    try:
        log.write([("", "before", "foo", "0x0", "7", "07")])
        usage.free = (disk.DEFAULT * disk.MIB) + 10
        with pytest.raises(disk.DiskStop):
            log.files[""].write("X" * disk.MIB)
        usage.free = 1000 * disk.MIB
        with pytest.raises(disk.DiskStop):
            log.files[""].write("more")
    finally:
        log.close()
    assert (
        (log.path / "variables.txt").read_text().splitlines()[-1].startswith("before")
    )


def test_capture_stops_without_reconnect(tmp_path, usage):
    stop = Event()

    class Link:
        def read(self, address, width):
            usage.now += 2
            usage.free = disk.MIB
            return bytes(width)

    capture = Capture("x", Point(0x20000000, 4, "I"), False)
    timeout = Timer(5, stop.set)
    timeout.start()
    try:
        with pytest.raises(disk.DiskStop):
            capture.run(Link(), stop, tmp_path, False)
    finally:
        timeout.cancel()
    assert stop.is_set() and (capture.path / "disk_stop.txt").exists()
    assert capture.path.joinpath("variables.txt").read_text().count("\n") == 1


def test_night_disk_stop_generates_report_and_terminal_exit(tmp_path, usage):
    class Demo:
        closed = False

        def open(self, reset):
            pass

        def close(self):
            Demo.closed = True

    def read(*args):
        usage.free = disk.MIB
        usage.now += 2
        return [("", "now", "x", "0x0", "7", "07")]

    data = dict(
        demo=True,
        adapter="auto",
        config=dict(enabled=True, rules={}, learn=8),
        plan=[["", "x", dict(address=0x20000000, size=4, fmt="I")]],
    )
    (tmp_path / "night.json").write_text(json.dumps(data))
    assert run(tmp_path, Demo, read) == 42
    assert Demo.closed
    assert "резерв" in next(tmp_path.glob("*/morning.txt")).read_text(encoding="utf-8")
    assert "Мало места" in json.loads((tmp_path / "heartbeat").read_text())[1]


def test_night_error_does_not_restart_when_disk_full(tmp_path, monkeypatch):
    def no_space(*args, **kwargs):
        raise OSError("filesystem full")

    monkeypatch.setattr(Path, "write_text", no_space)
    assert run(tmp_path, None, None) == 42
