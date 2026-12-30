import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import time
from main import Monitor, QApplication, Qt


def test_sessions(tmp_path):
    app = QApplication.instance() or QApplication([])
    w = Monitor()

    def wait(condition):
        deadline = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < deadline
            app.processEvents()
            time.sleep(0.01)

    try:
        w.base = tmp_path
        w.demo.setChecked(True)
        w.peripherals.item(1).setCheckState(Qt.Checked)
        w.connect_btn.click()
        wait(w.log_btn.isEnabled)
        for _ in range(2):
            w.log_btn.click()
            path = w.log.path
            wait(lambda: len((path / "reg_TIM2.txt").read_text().splitlines()) > 1)
            w.log_btn.click()
            assert "temperature" in (path / "variables.txt").read_text()
            assert "ODR" in (path / "reg_GPIOA.txt").read_text()
            assert "ODR" not in (path / "reg_TIM2.txt").read_text()
        assert len(list(tmp_path.iterdir())) == 2
        w.variables.selectRow(0)
        w.track_btn.click()
        wait(lambda: w.capture and w.capture.count >= 2)
        w.track_btn.click()
        wait(lambda: w.device is None)
        assert len(list(tmp_path.iterdir())) == 3
        w.connect_btn.click()
        wait(w.log_btn.isEnabled)
        w.connect_btn.click()
        wait(lambda: w.device is None)
    finally:
        w.close()


def test_mini_warning():
    from unittest.mock import patch
    from firmware_ui import FirmwareDialog, QMessageBox

    app = QApplication.instance() or QApplication([])
    w = Monitor()
    try:
        with patch("firmware_ui.check", return_value="Mini"):
            dialog = FirmwareDialog(w, "mini", w.executor)
            dialog.pending.result(timeout=3)
            dialog.result()
            assert dialog.upgrade.isEnabled()
            with (
                patch.object(
                    QMessageBox, "warning", return_value=QMessageBox.No
                ) as warning,
                patch("firmware_ui.QFileDialog.getOpenFileName") as choose,
            ):
                dialog.upgrade.click()
                warning.assert_called_once()
                choose.assert_not_called()
            with (
                patch.object(QMessageBox, "warning", return_value=QMessageBox.Yes),
                patch(
                    "firmware_ui.QFileDialog.getOpenFileName", return_value=("", "")
                ) as choose,
            ):
                dialog.upgrade.click()
                choose.assert_called_once()
            dialog.close()
    finally:
        w.close()


def test_union_and_fade(tmp_path):
    from main import sample
    from unittest.mock import Mock

    app = QApplication.instance() or QApplication([])
    w = Monitor()
    try:
        w.demo.setChecked(True)
        w.name.setText("sensor")
        w.add()
        data = bytes.fromhex("010000000000803f")
        probe = Mock()
        probe.read.return_value = data
        rows = sample(probe, [r for r in w.plan if r[1].startswith("sensor")], w.stop)
        probe.read.assert_called_once_with(0x20000010, 8)
        assert rows[-2][4] == "1" and rows[-1][4] == "1065353216"
        i = w.indices["sensor.data"]
        w.fold(i, 0)
        assert w.variables.isRowHidden(i + 1)
        w.fold(i, 0)
        assert not w.variables.isRowHidden(i + 1)
        w.variables.update_value(i, "1", "01")
        assert not w.variables.flashes
        w.variables.update_value(i, "2", "02")
        assert i in w.variables.flashes
        w.variables.flashes[i] -= 1
        w.variables.fade()
        assert not w.variables.flashes
        from capture import Capture
        from symbols import descendants

        c = Capture("sensor", w.watch["sensor"], False, descendants(w.watch, "sensor"))

        def read(*args):
            w.stop.set()
            return data

        probe.read.side_effect = read
        c.run(probe, w.stop, tmp_path, True)
        assert "sensor.data.temp" in (c.path / "variables.txt").read_text(
            encoding="utf-8"
        )
    finally:
        w.close()
