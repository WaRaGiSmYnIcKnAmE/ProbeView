import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QWidget
from symbols import Point
from triggers import Trigger, TriggerDialog


def test_rising_and_gaps():
    t = Trigger({"expression": "temperature > 85 && motor_enabled == 0"})
    v = dict(temperature=90, motor_enabled=0)
    assert "temperature=90" in t.check(v)
    assert t.check(v) is None
    assert t.check({}) is None
    assert t.check(dict(v, temperature=float("nan"))) is None
    assert not t.check(v)
    assert not t.check(dict(v, motor_enabled=1))
    assert t.check(v)
    t.reset()
    assert t.check(v)
    assert not Trigger({}).check(v)


def test_expression():
    t = Trigger(
        {"expression": "!fault && (data[2].flags & 0x80) != 0 || adc < -1.5e-2"}
    )
    values = {"fault": 0, "data[2].flags": 128, "adc": 0}
    assert t.check(values)
    assert not t.check(dict(values, fault=1))
    assert t.check(dict(values, fault=1, adc=-0.1))
    assert not t.check({"adc": -3})
    assert not t.check({**values, "data[2].flags": 0.1})


@pytest.mark.parametrize(
    "bad",
    [
        "x = 0",
        "x()",
        "__import__('os')",
        "x[1+2]",
        "1 > 0",
        "x + 3",
        "(x || y",
        "x >",
        "x < y < z",
        "!" * 140 + "y",
        "y > 1e500",
        "k" * 513,
    ],
)
def test_bad_input(bad):
    with pytest.raises(ValueError):
        Trigger({"expression": bad})


def test_trigger_ui():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.plan = [("GPIOA", "IDR", Point(0, 4, "I"))]
    parent.trigger_config = {}
    dialog = TriggerDialog(parent)
    dialog.enabled.setChecked(True)
    dialog.input.setText("missing > 3")
    assert not dialog.validate()
    dialog.input.setText("GPIOA.IDR == 4")
    dialog.halt.setChecked(True)
    dialog.save()
    assert parent.trigger_config == {"expression": "GPIOA.IDR == 4", "halt": True}
    parent.close()
