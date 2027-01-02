import shutil
import time
import pytest
from main import Monitor, QApplication


@pytest.mark.skipif(not shutil.which("rustc"), reason="requires Rust")
def test_night_duty(tmp_path):
    app = QApplication.instance() or QApplication([])
    parent = Monitor()
    parent.demo.setChecked(True)
    parent.base = tmp_path
    parent.start_night()
    dialog = parent.duty
    root = dialog.root
    try:
        for i in range(250):
            if (root / "heartbeat").exists() or dialog.child.poll() is not None:
                break
            time.sleep(0.1)
        dialog.refresh()
        assert "кадров" in dialog.info.text(), dialog.info.text()
    finally:
        dialog.reject()
        dialog.child.wait(timeout=30)
        dialog.refresh()
        parent.close()
    assert next(root.glob("*/morning.txt")).stat().st_size
    assert next(root.glob("*/variables.txt")).stat().st_size > 60
