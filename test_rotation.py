from datetime import datetime, timedelta, timezone

import pytest

from compare_sessions import compare
from recorder import Recorder
from replay import Timeline
from rotation import RotationPolicy, lines
from sessions import files, gaps, records
from sleep_report import ticks


def row(i, group=""):
    t = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=i)
    return (group, t.isoformat(), "wake", "0x01", str(i), "00")


def test_size_rotation(tmp_path):
    log = Recorder(tmp_path, ["", "GPIO"], rotation=RotationPolicy(max_bytes=90))
    with log.stream("trace.txt") as trace, log.stream("events.txt") as events:
        trace.write("seq\tms\thex\n")
        for i in range(12):
            log.write([row(i), row(i, "GPIO")])
            trace.write(f"{i}\t{i}\t00\n")
            events.write(f"{row(i)[1]}\t{i}\tdata\n")
    log.close()
    assert len(list((log.path / "parts").glob("*.gz"))) > 20
    assert len(files(log.path)) == 2
    for path in files(log.path):
        assert [v for _, _, v in records(path)] == list(range(12))
    assert list(ticks(log.path / "trace.txt")) == [(i, i) for i in range(12)]
    assert len(list(lines(log.path / "events.txt"))) == 12
    timeline = Timeline(log.path)
    try:
        assert timeline.end - timeline.start == 11
        assert timeline.snapshot(timeline.start)["GPIO.wake"][1] == 0
    finally:
        timeline.close()
    fresh = Recorder(tmp_path, ["", "GPIO"])
    for i in range(12):
        fresh.write([row(i), row(i, "GPIO")])
    fresh.close()
    assert "Первое отличие" not in compare(log.path, fresh.path)
    assert "пар 12 " in compare(log.path, fresh.path)


def test_elapsed(tmp_path):
    now = 0
    log = Recorder(tmp_path, [""], rotation=RotationPolicy(clock=lambda: now))
    with log.stream("anomalies.txt") as f:
        f.write("time\tchannel\ttype\treason\n")
        for i, now in enumerate([0, 3599, 3600]):
            log.write([row(i)])
            f.write(f"{row(i)[1]}\tSWD\tРазрыв связи\tx\n")
    log.close()
    assert len(list((log.path / "parts").glob("*.gz"))) == 2
    assert len(gaps(log.path)) == 3
    assert len((log.path / "variables.txt").read_text().splitlines()) == 2


def test_compression_failure(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("rotation.shutil.copyfileobj", fail)
    log = Recorder(tmp_path, [""], rotation=RotationPolicy(max_bytes=1))
    for i in range(4):
        log.write([row(i)])
    log.close()
    assert len(list((log.path / "parts").iterdir())) == 3
    assert len(list(records(log.path / "variables.txt"))) == 4
    (log.path / "parts" / "variables.txt.00000002").unlink()
    with pytest.raises(OSError):
        list(records(log.path / "variables.txt"))
