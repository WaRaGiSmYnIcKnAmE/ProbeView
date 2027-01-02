import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json

import pytest

import profiles
from main import Monitor, QApplication
from symbols import Point


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    win = Monitor()
    win.timer.stop()
    win.demo.setChecked(True)
    win.config = {"enabled": True, "learn": 24, "rules": {"counter": {"counter": True}}}
    try:
        yield win
    finally:
        win.close()
        app.processEvents()


def test_save_and_load_demo(tmp_path, window):
    w = window
    w.trigger_config = {"expression": "counter > 123", "halt": True}
    w.interval.setValue(350)
    w.name.setText("sensor")
    w.add()
    path = tmp_path / "тест.pv.json"
    profiles.save(w, path)
    w.watch = {}
    w.trigger_config = {}
    w.config["rules"].clear()
    w.interval.setValue(200)
    w.populate([])
    profiles.restore(w, path)
    assert w.selected() == ["GPIOA"]
    assert "sensor.data.temp" in w.watch
    assert w.config["rules"]["counter"]["counter"]
    assert w.interval.value() == 350
    assert w.trigger_config == {"expression": "counter > 123", "halt": False}
    assert not w.device


@pytest.mark.parametrize(
    "patch",
    [
        {"format": "ProbeView/9"},
        {"trigger": "abs(speed) > 2"},
        {"trigger": "ghost == 0"},
        {"analysis": {"enabled": True, "learn": 8, "rules": {"speed": {"step": -1}}}},
        {"peripherals": ["MISSING"]},
        {"watch": ["missing"]},
        {"demo": False},
    ],
)
def test_bad_profile_preserves_state(window, tmp_path, patch):
    file = tmp_path / "bad.pv.json"
    profiles.save(window, file)
    data = json.loads(file.read_text(encoding="utf-8"))
    data.update(patch)
    file.write_text(json.dumps(data), encoding="utf-8")
    old = window.plan
    with pytest.raises(ValueError):
        profiles.restore(window, file)
    assert old is window.plan


def test_project_relative_sources_and_checksum(window, tmp_path, monkeypatch):
    w = window
    w.demo.setChecked(False)
    axf = tmp_path / "app.axf"
    axf.write_bytes(b"fixture")
    svd = tmp_path / "peripherals.svd"
    svd.write_bytes(b"fixture")
    w.sources = [str(axf), str(svd), "app.uvprojx", "Debug"]
    w.project_rules = {"wake": {"counter": True, "origins": ["app.c:10"]}}
    w.config = {"enabled": True, "learn": 8, "rules": {"wake": {"timeout": 12}}}
    w.symbols = w.watch = {"wake": Point(0x20000000, 4, "I")}
    w.blocks = {"TIM2": {"CNT": Point(0x40000024, 4, "I")}}
    w.populate(["TIM2"])
    dest = tmp_path / "setup.pv.json"
    profiles.save(w, dest)
    monkeypatch.setattr(
        profiles, "load_symbols", lambda _: {"wake": Point(0x20000000, 4, "I")}
    )
    monkeypatch.setattr(
        profiles, "load_svd", lambda _: {"TIM2": {"CNT": Point(0x40000024, 4, "I")}}
    )
    w.symbols = w.watch = w.blocks = w.project_rules = {}
    w.populate([])
    w.reset.setChecked(True)
    w.cpu_action.setChecked(True)
    assert json.loads(dest.read_bytes())["axf"]["file"] == "app.axf"
    profiles.restore(w, dest)
    assert "wake" in w.watch and w.selected() == ["TIM2"]
    assert w.session_config()["rules"]["wake"] == {
        "counter": True,
        "origins": ["app.c:10"],
        "timeout": 12,
    }
    assert not w.reset.isChecked() and not w.cpu_action.isChecked()
    axf.write_bytes(b"new")
    with pytest.raises(ValueError, match="изменился"):
        profiles.restore(w, dest)


def test_connected_restore_rejected(window, tmp_path):
    window.pending = object()
    try:
        with pytest.raises(ValueError, match="отключите"):
            profiles.restore(window, tmp_path / "file.pv.json")
    finally:
        window.pending = None


def test_profile_coverage(tmp_path, window):
    pytest.importorskip("event_count")
    window.coverage_config = {"name": "counter", "bits": 32}
    file = tmp_path / "coverage.pv.json"
    profiles.save(window, file)
    window.coverage_config = {}
    profiles.restore(window, file)
    assert window.coverage_config == {"name": "counter", "bits": 32}
