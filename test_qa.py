"""Cross-feature regression tests with a simulated, single-owner debug probe."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from concurrent.futures import ThreadPoolExecutor
from threading import get_ident, Event
from unittest.mock import patch

import pytest

from blackbox import DHCSR, HALTED, DCRSR
from test_blackbox import Model
from capture import Capture
from main import Monitor, QApplication, QMessageBox
from recorder import Recorder
from scope import edge
from sessions import Live
from symbols import Point


class Board(Model):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.closed = False

    def read(self, addr, size):
        self.calls.append(get_ident())
        return super().read(addr, size)

    def write_debug(self, addr, value):
        self.calls.append(get_ident())
        super().write_debug(addr, value)

    def close(self):
        self.calls.append(get_ident())
        self.closed = True


@pytest.fixture
def monitor(tmp_path):
    app = QApplication.instance() or QApplication([])
    w = Monitor()
    w.timer.stop()
    w.adapter.setCurrentIndex(0)
    w.base = tmp_path
    w.config = dict(enabled=True, learn=8, rules={})
    w.watch = {"flag": Point(0x20000008, 4, "I")}
    w.operation = "open"
    w.device = Board()
    w.refresh()
    w.show()
    app.processEvents()
    try:
        yield w
    finally:
        if w.isVisible():
            w.close()
        app.processEvents()


def record_sample(w):
    w.record()
    assert w.log is not None
    w.poll()
    w.pending.result(timeout=3)
    w.poll()


@pytest.mark.parametrize("quit_while_halted", [True, False])
def test_trigger_hold_monitor(monitor, quit_while_halted):
    w = monitor
    dev = w.device
    w.trigger_config = {"expression": "flag != 0", "halt": True}
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.Yes):
        record_sample(w)
    assert w.diagnostic.paused.wait(2)
    w.poll()
    assert w.resume_btn.isVisible()
    assert dev.mem[DHCSR] & HALTED
    folder = w.log.path
    if not quit_while_halted:
        w.resume_btn.click()
        w.pending.result(timeout=3)
        w.poll()
        assert not dev.mem[DHCSR] & HALTED
    w.close()
    assert not dev.mem[DHCSR] & HALTED
    assert dev.closed
    assert len(set(dev.calls)) == 1 and get_ident() not in dev.calls
    assert list(folder.glob("Anomaly_*/CPU_*/cpu.json"))
    assert (folder / "summary.txt").is_file()


def test_hold_declined_does_not_log_or_halt(monitor):
    monitor.trigger_config = {"expression": "flag != 0", "halt": True}
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.No):
        monitor.record()
    assert not monitor.device.calls
    assert monitor.log is None and not list(monitor.base.iterdir())


def test_no_debug_writes_on_normal_trigger(monitor):
    monitor.trigger_config = {"expression": "flag != 0", "halt": False}
    record_sample(monitor)
    assert monitor.analysis.total == 1
    assert not monitor.device.writes
    assert monitor.live.samples()[-1][1]["flag"] == 0x03020100


def test_snapshot_worker_failure_resumes_before_reporting(monitor, monkeypatch):
    w = monitor
    dev = w.device

    def fail(*args):
        raise OSError("storage unavailable")

    monkeypatch.setattr("blackbox._save", fail)
    w.cpu_action.setChecked(True)
    w.trigger_config = {"expression": "flag != 0", "halt": False}
    record_sample(w)
    with pytest.raises(OSError, match="storage unavailable"):
        w.pending.result(timeout=3)
    assert not dev.mem[DHCSR] & HALTED
    assert any(reg == DCRSR for reg, _ in dev.writes)
    w.poll()
    w.pending.result(timeout=3)
    w.poll()
    assert dev.closed
    assert w.device is None and w.log is None
    assert "storage unavailable" in w.status.text()


def test_scope_and_trigger_reset_across_dropout(tmp_path):
    stream = Live()
    stop = Event()

    class Lost:
        data = iter([1, 0, None, 1, 1, 0])

        def read(self, *args):
            v = next(self.data)
            if v is None:
                raise ConnectionError("SWD")
            if v == 0 and getattr(self, "restored", False):
                stop.set()
            return bytes([v])

        def open(self, reset):
            assert not reset
            self.restored = True

        def close(self):
            pass

    c = Capture("signal", Point(0x20000000, 1, "B"), False)
    c.config = dict(
        enabled=True, learn=8, rules={}, trigger={"expression": "signal==1"}
    )
    c.live = stream
    c.run(Lost(), stop, tmp_path, False)
    data = stream.samples()
    assert [row.get("signal") for _, row in data] == [1, 0, None, 1, 0]
    assert edge(data, "signal", 0.5, True, -1) is None
    assert c.analysis.gaps == 1 and c.analysis.total == 2


def test_fast_capture_propagates_disk_failure(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(Recorder, "write", fail)
    c = Capture("flag", Point(0x20000008, 4, "I"), False)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(c.run, Board(), stop, tmp_path, False)
        try:
            with pytest.raises(OSError, match="disk full"):
                future.result(timeout=3)
            assert stop.is_set()
        finally:
            stop.set()
