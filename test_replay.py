import os
from threading import Event
from concurrent.futures import CancelledError
from time import monotonic, sleep
from datetime import datetime
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QWidget
from replay import Timeline, ReplayDialog


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "variables.txt").write_text(
        "time\tname\taddress\tvalue\thex\n"
        "2026-01-01T22:00:00+03:00\twake\t0x01\t18446744073709551615\t0\n"
        "2026-01-01T22:00:01+03:00\twake\t0x01\t1\t1\n"
        "2026-01-01T22:00:01+03:00\twake\t0x01\t2\t2\n"
        "2026-01-01T22:00:07+03:00\twake\t0x01\t3\t3\n"
        "incomplete"
    )
    (tmp_path / "reg_GPIOA.txt").write_text(
        "2026-01-01T22:00:01.100+03:00\tIDR\t0x04\t2\t0\n"
    )
    (tmp_path / "anomalies.txt").write_text(
        "2026-01-01T22:00:04+03:00\tSWD\tРазрыв связи\tUSB\n", encoding="utf-8"
    )
    return tmp_path


def test_replay_boundaries(folder):
    t = Timeline(folder)
    try:
        assert (
            t.start == datetime.fromisoformat("2026-01-01T19:00:00+00:00").timestamp()
        )
        assert t.snapshot(t.start) == {"wake": (t.start, 2**64 - 1)}
        assert t.snapshot(t.start + 1) == {"wake": (t.start + 1, 2)}
        assert t.adjacent(t.start, True) == t.start + 1
        assert t.adjacent(t.end, False) == t.start + 1.1
        assert t.snapshot(t.start + 1.1)["GPIOA.IDR"][1] == 2
        assert t.snapshot(t.start + 4) == {}
        assert t.snapshot(t.end) == {"wake": (t.end, 3)}
    finally:
        t.close()


def test_cancel_replay(folder, tmp_path):
    event = Event()
    event.set()
    with pytest.raises(CancelledError):
        Timeline(folder, event)
    with pytest.raises(ValueError):
        Timeline(tmp_path / "absent")


def test_dialog(folder):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.base = folder
    w = ReplayDialog(parent)
    w.show()
    try:
        w.load(folder)
        limit = monotonic() + 5
        while w.future:
            assert monotonic() < limit
            app.processEvents()
            sleep(0.01)
        assert w.timeline
        w.step(True)
        w.pin()
        w.step(False)
        assert w.table.item(1, 3).text() == str(2**64 - 3)
        w.jump_gap(1)
        assert w.table.item(1, 2).text() == "—"
        w.slider.setValue(w.slider.maximum())
        assert w.table.item(1, 3).text() == "—"
        w.toggle()
        assert w.b == w.timeline.start
        w.pause()
        w.search.setText("wake")
        assert w.table.isRowHidden(0)
    finally:
        w.close()
        parent.close()
    assert w.timeline is None


def test_capture_gap_without_analysis(tmp_path):
    (tmp_path / "variables.txt").write_text(
        "2027-01-01T00:00:00+00:00\tspeed\t0x01\t2\t0\n"
    )
    (tmp_path / "events.txt").write_text(
        "2027-01-01T00:00:02+00:00\t1\tРазрыв связи • USB\n", encoding="utf-8"
    )
    timeline = Timeline(tmp_path)
    try:
        assert not timeline.snapshot(timeline.end)
    finally:
        timeline.close()
