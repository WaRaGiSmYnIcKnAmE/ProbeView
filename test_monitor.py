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
