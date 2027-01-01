import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import Qt
from scope import edge, ScopeDialog, nearest


def test_edge():
    data = [(0, {"a": 0}), (0.01, {"b": 3}), (0.012, {"a": 1}), (0.013, {"a": 0})]
    assert edge(data, "a", 0.5, True, 0) == 0.012
    assert edge(data, "a", 0.5, False, 0) == 0.013
    assert edge(data, "a", 0.5, True, 0.012) is None
    data[1] = (0.01, {})
    assert edge(data, "a", 0.5, True, 0) is None
    assert nearest([(0, 2), (4, 7)], 3.9) == (4, 7)


def test_scope():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    data = [(i / 100, {"a": 0, "b": i}) for i in range(500)]
    parent.live = type("Live", (), {"samples": lambda self: data})()
    window = ScopeDialog(parent)
    try:
        window.show()
        app.processEvents()
        assert window.names == ["a", "b"]
        window.toggle_arm()
        data.extend([(5, {"a": 1}), (5.01, {"a": 0})])
        window.refresh()
        assert window.frozen and window.trigger == 5
        data.append((8, {"a": 100}))
        assert window.samples[-1][0] == 5.01
        window.steps.setChecked(True)
        window.cursors = {"A": 4, "B": 5}
        window.describe()
        assert "Δt" in window.info.text()
        assert not window.grab().isNull()
        window.toggle_pause()
        assert window.end == 8 and not window.cursors
        window.channels.item(1).setCheckState(Qt.Unchecked)
        assert window.names == ["a"]
    finally:
        window.close()
        parent.close()
