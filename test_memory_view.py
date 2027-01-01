import os
from unittest.mock import Mock, patch
import pytest
from PySide6.QtWidgets import QApplication, QDialog, QCheckBox, QMessageBox
from memory_view import MemoryDialog, region, statistics, guard_rule
from sessions import Live
from symbols import Point


def test_regions():
    assert region(0x08000000, 1024) == "Flash STM32"
    assert region(0x20000000, 1) == "SRAM"
    assert region(0x3FFFFFFF, 2) == "Другая"


def test_stats():
    frames = [
        (0, {"guard": 8}),
        (1, {}),
        (2, {"guard": 2}),
        (3, {"guard": 3}),
        (5, {"guard": 2}),
    ]
    assert statistics(frames, "guard", {"low": 2, "high": 2}) == {
        "last": 2,
        "last_failure": 3,
        "failed": 1,
        "minimum": 2,
        "maximum": 3,
        "samples": 3,
    }
    assert statistics(frames, "absent", {}) == {}


def test_bounds():
    assert guard_rule(Point(0, 4, "I"), "0xFFFFFFFF", "guard") == {
        "low": 4294967295,
        "high": 4294967295,
    }
    assert guard_rule(Point(0, 2, "H"), "100", "free") == {"low": 100}
    with pytest.raises(ValueError):
        guard_rule(Point(0, 1, "b"), "128", "used")
    with pytest.raises(ValueError):
        guard_rule(Point(0, 1, "unsigned", 2, 3), "8", "guard")


def test_memory_dialog():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    parent = QDialog()
    parent.demo = QCheckBox()
    parent.demo.setChecked(True)
    parent.config = {"enabled": False, "rules": {"guard": {"step": 4}}}
    parent.settings_key = "test"
    parent.preferences = Mock()
    parent.live = Live()
    parent.live.publish([("", "now", "guard", "0x01", "4", "0x04")])
    parent.log = parent.capture = None
    parent.watch = parent.symbols = {"guard": Point(0, 1, "B")}
    dialog = MemoryDialog(parent)
    try:
        dialog.limit.setText("0xFF")
        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
            patch.object(QMessageBox, "information"),
        ):
            dialog.save_rule()
        assert parent.config == {
            "enabled": True,
            "rules": {"guard": {"low": 255, "high": 255, "step": 4}},
        }
        assert dialog.detail["stats"]["failed"] == 1
        parent.preferences.setValue.assert_called_once()
    finally:
        dialog.close()
