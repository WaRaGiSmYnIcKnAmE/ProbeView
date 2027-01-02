import pytest
from event_count import EventCount, validate
from recorder import Recorder
from symbols import Point


def frame(value):
    return [("", "2026-01-01T00:00:00", "seq", "0x20000000", str(value), "0x00")]


def test_distinct_events():
    c = EventCount("seq", 32)
    for value in [10, 10, 10]:
        c.feed(frame(value))
    assert "%" not in c.brief()
    for value in [11, 14, 14, 15]:
        c.feed(frame(value))
    assert (c.observed, c.missed, c.max_jump) == (3, 2, 3)
    assert "60.00%" in c.brief()
    c.observed = 1000000
    assert "99.99%" in c.brief()


@pytest.mark.parametrize("bits", [8, 16, 32])
def test_wrap_reset_gap(bits):
    c = EventCount("seq", bits)
    for value in [(1 << bits) - 2, 1, 7, 0, 1]:
        c.feed(frame(value))
    assert (c.wraps, c.ambiguous, c.missed) == (1, 1, 7)
    assert "%" not in c.brief()
    c.gap()
    for value in [60, "?", 62, -1, 1 << bits, 90]:
        c.feed(frame(value))
    assert (c.missed, c.invalid, c.gaps) == (7, 3, 1)


def test_validate():
    watch = {"seq": Point(123, 1, "B"), "temp": Point(4, 4, "f")}
    good = {"name": "seq", "bits": 8}
    assert validate(good, watch) == good
    for bad in [
        None,
        dict(name="temp", bits=32),
        dict(name="seq", bits=16),
        dict(good, observed=1),
    ]:
        with pytest.raises(ValueError):
            validate(bad, watch)


@pytest.mark.parametrize("enabled", [False, True])
def test_session_and_morning(tmp_path, enabled):
    from health import Health

    log = Recorder(
        tmp_path,
        [""],
        config=dict(
            enabled=enabled, learn=8, rules={}, coverage=dict(name="seq", bits=32)
        ),
    )
    health = Health(log.path)
    health.start()
    try:
        log.write(frame(1))
        log.write(frame(4))
        if enabled:
            log.analysis.gap("USB")
            log.write(frame(98))
        assert "2" in log.coverage_status
    finally:
        log.close()
        health.close()
    report = (log.path / "coverage.txt").read_text(encoding="utf-8").strip()
    assert "приращений 1" in report
    if enabled:
        assert report in (log.path / "morning.txt").read_text(encoding="utf-8")
        assert "Разрывов связи 1" in report
        assert "%" not in report


def test_buffer_report(tmp_path):
    from test_ring import Memory, ring, VAR
    from capture import Capture

    dev = Memory()
    for seq in range(1, 7):
        dev.put(seq, seq)
    c = Capture("pulse", VAR, False)
    c.ring = ring()
    c.run(dev, dev.stop, tmp_path, False)
    report = (c.path / "coverage.txt").read_text(encoding="utf-8")
    assert "записано 4" in report and "переполнении 2" in report


def test_menu(tmp_path, monkeypatch):
    from main import QApplication, Monitor
    from PySide6.QtWidgets import QInputDialog

    app = QApplication.instance() or QApplication([])
    parent = Monitor()
    try:
        parent.demo.setChecked(True)
        monkeypatch.setattr(QInputDialog, "getItem", lambda *a: (a[3][1], True))
        parent.coverage_action.trigger()
        assert parent.session_config()["coverage"] == dict(name="counter", bits=32)
        del parent.watch["counter"]
        parent.refresh()
        assert parent.session_config()["coverage"] == {}
    finally:
        parent.close()
