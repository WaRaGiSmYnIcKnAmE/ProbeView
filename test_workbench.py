import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QCoreApplication, QEvent
from main import Monitor, QApplication
from diagnostics import SnapshotTask
from test_blackbox import Model
from blackbox import DHCSR, HALTED
from recorder import Recorder


def test_hold_and_foreign_stop(tmp_path):
    task = SnapshotTask()
    dev = Model()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(task.run, dev, tmp_path, "", True)
        try:
            assert task.paused.wait(2)
            assert dev.mem[DHCSR] & HALTED
        finally:
            task.release.set()
        job.result(timeout=3)
    assert not dev.mem[DHCSR] & HALTED
    assert (tmp_path / "exception.txt").is_file()
    dev.mem[DHCSR] |= HALTED
    task.run(dev, tmp_path, "", True)
    assert dev.mem[DHCSR] & HALTED


def test_trigger_incident(tmp_path):
    log = Recorder(
        tmp_path,
        [""],
        config=dict(
            enabled=True,
            learn=8,
            rules={},
            trigger={"expression": "sensor.temp>30 && state==1"},
        ),
    )
    for temp, state in [(30, 1), (31, 1), (32, 1), (33, 0), (34, 1)]:
        log.write(
            [
                ("", "now", "sensor.temp", "", str(temp), ""),
                ("", "now", "state", "", str(state), ""),
            ]
        )
    assert log.analysis.total == 2
    log.close()
    assert "Условие" in (log.path / "Anomaly_00001/report.txt").read_text(
        encoding="utf-8"
    )


def test_tool_windows():
    app = QApplication.instance() or QApplication([])
    w = Monitor()
    try:
        w.demo.setChecked(True)
        for label, action in w.tool_actions.items():
            action.trigger()
            app.processEvents()
            assert len(w.dialogs) == 1, label
            dialog = next(iter(w.dialogs.values()))
            dialog.close()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert not w.dialogs, label
    finally:
        w.close()


def test_snapshot_preserves_active_timeout():
    from analysis_engine import Signal
    signal = Signal(10, {"timeout": 10})
    signal.changed = 0
    assert signal.check_time(10)
    signal.exclude_pause(7)
    assert signal.changed == 7
    assert not signal.check_time(30)
