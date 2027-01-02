import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest
from PySide6.QtCore import QSettings

from main import Monitor, QApplication
import recovery


def test_reused_pid_and_bad_settings(tmp_path):
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    root = tmp_path / "Night_crashed"
    root.mkdir()
    pid, birth = recovery.identity(os.getpid())
    for bad in ("null", "broken", "{}", json.dumps([str(root), [pid, birth - 1]])):
        settings.setValue(recovery.KEY, bad)
        assert recovery.find(settings) is None
    assert not (root / "STOP").exists()


def test_exclusive_start():
    first = recovery.start_lock()
    try:
        with pytest.raises(OSError):
            recovery.start_lock()
    finally:
        first.unlock()


@pytest.mark.skipif(not shutil.which("rustc"), reason="requires Rust")
def test_crash_and_rejoin(tmp_path):
    app = QApplication.instance() or QApplication([])
    script = """
from pathlib import Path
from main import QApplication, Monitor
from PySide6.QtCore import QSettings
import os,sys
app=QApplication([])
w=Monitor()
w.base=Path(sys.argv[1])
w.preferences=QSettings(str(w.base/"prefs.ini"),QSettings.IniFormat)
w.demo.setChecked(True)
import profiles
w.coverage_config={"name":"counter","bits":32}
profiles.save(w,w.base/"demo.pv.json")
w.coverage_config={}
profiles.restore(w,w.base/"demo.pv.json")
w.preferences.setValue("disk_reserve_mib",64)
w.start_night()
assert hasattr(w,'duty'),w.status.text()
os._exit(17)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).parent,
        timeout=60,
    )
    assert result.returncode == 17
    root = next(tmp_path.glob("Night_*"))
    w = Monitor()
    w.preferences = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    try:
        assert w.rejoin_night()
        d = w.duty
        assert d.root == root
        for _ in range(200):
            if (root / "heartbeat").exists():
                break
            time.sleep(0.1)
        d.refresh()
        assert "кадров" in d.info.text()
        assert not (root / "STOP").exists()
        d.reject()
        assert (root / "STOP").exists()
        for _ in range(200):
            if d.child.poll() is not None:
                break
            time.sleep(0.1)
        assert d.child.poll() == 0
        d.refresh()
        assert len(list(root.glob("*/morning.txt"))) == 1
        config = json.loads((root / "night.json").read_text(encoding="utf-8"))["config"]
        assert config["disk_reserve_mib"] == 64
        report = next(root.glob("*/morning.txt")).read_text(encoding="utf-8")
        assert "Счётчик событий МК • counter" in report
        assert next(root.glob("*/coverage.txt")).is_file()
        assert (root / "watchdog.txt").read_text().count("starting acquisition") == 1
        assert recovery.find(w.preferences) is None
    finally:
        (root / "STOP").touch()
        w.close()


def test_worker_survives_lost_guardian(tmp_path):
    root = tmp_path / "Night_orphan"
    root.mkdir()
    recovery.register_worker(root)
    handle = recovery.Attached(root, [-1, 0])
    assert handle.poll() is None
    (root / "worker-id.json").write_text("null")
    assert handle.poll() != 0
    (root / "finished").touch()
    assert handle.poll() == 0
