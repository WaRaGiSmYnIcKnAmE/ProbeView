from io import StringIO
from xml.etree import ElementTree
import json
from analysis_engine import Analysis, Signal
from recorder import Recorder


def rows(**values):
    return [
        ("", "2026-01-01T04:14:00", k, "0x20000000", str(v), "0x00")
        for k, v in values.items()
    ]


def test_night(tmp_path):
    now = 0
    stream = StringIO()
    a = Analysis(tmp_path, {"learn": 24, "rules": {}}, stream, lambda: now)
    for i in range(3600):
        now = 8 * i
        a.feed(rows(wake=i, state=i % 3))
    assert a.trained == 2 and a.total == 0
    now += 16
    a.feed(rows(wake=0, state=7))
    assert a.counts["wake", "Возможный сброс"] == 1
    assert a.counts["wake", "Пауза"] == 1
    assert a.counts["state", "Новый переход"] == 1
    a.gap("USB")
    now += 800
    a.feed(rows(wake=200, state=2))
    assert a.total == 4 and a.gaps == 1
    a.close()
    folder = tmp_path / "Anomaly_00001"
    assert len((folder / "before.txt").read_text().splitlines()) == 12
    assert "wake" in (folder / "after.txt").read_text()
    ElementTree.parse(folder / "graph.svg")
    assert (
        json.loads((tmp_path / "profiles.json").read_text(encoding="utf-8"))["wake"][
            "период"
        ]
        == 8
    )
    assert "Разрыв связи" in stream.getvalue()


def test_manual_and_timeout(tmp_path):
    now = 0
    a = Analysis(
        tmp_path,
        {
            "learn": 24,
            "rules": {
                "current": {"high": 2, "when": "pump", "equals": 0},
                "pump": {"timeout": 10},
            },
        },
        StringIO(),
        lambda: now,
    )
    a.feed(rows(current=3, pump=1))
    assert not a.total
    now = 1
    a.feed(rows(current=3, pump=0))
    assert a.total == 1
    now = 12
    a.tick()
    assert a.total == 2
    now = 90
    a.tick()
    assert a.total == 2 and a.incident is None
    a.close()


def test_learned_step():
    s = Signal(8, {})
    for i in range(9):
        assert not s.observe(17 + i * 0.2, i, {})
    assert s.observe(80, 9, {})[0][0] == "Необычный скачок"


def test_register_and_report(tmp_path):
    log = Recorder(
        tmp_path,
        ["", "GPIOA"],
        config=dict(enabled=True, learn=8, rules={"GPIOA.IDR": {"high": 1}}),
    )
    log.write([("GPIOA", "2026", "IDR", "0x01", "2", "0x02")])
    log.close()
    assert "GPIOA.IDR" in (log.path / "summary.txt").read_text(encoding="utf-8")


def test_rules_ui():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from main import Monitor, QApplication, AnalysisDialog

    app = QApplication.instance() or QApplication([])
    w = Monitor()
    try:
        w.demo.setChecked(True)
        d = AnalysisDialog(w)
        d.table.item(0, 2).setText("12,5")
        d.save()
        assert w.config["rules"]["counter"]["high"] == 12.5
    finally:
        w.close()


def test_recover_no_reset():
    from main import reconnect
    from unittest.mock import Mock, call

    dev = Mock()
    dev.open.side_effect = [OSError(), None]
    stop = Mock()
    stop.is_set.return_value = stop.wait.return_value = False
    reconnect(dev, stop)
    assert dev.open.call_args_list == [call(False), call(False)]


def test_analysis_disabled(tmp_path):
    log = Recorder(tmp_path, [""], config={"enabled": False})
    log.write(rows(wake=1))
    log.close()
    assert not (log.path / "anomalies.txt").exists()
