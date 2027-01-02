import json
import pytest
from release_check import version_key, latest, ReleaseCheck
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMenu


def test_order():
    assert (
        version_key("v1.0.0")
        < version_key("1.1.0-dev")
        < version_key("v1.1.0")
        < version_key("v1.10.0")
    )


def test_stable_only():
    data = dict(tag_name="v1.1.0", draft=False, prerelease=False)
    assert latest(json.dumps(data)) == "v1.1.0"
    for patch in (
        dict(draft=True),
        dict(prerelease=True),
        dict(tag_name="v1.0.0-dev"),
        dict(tag_name="v1.0.0/evil"),
        dict(tag_name=None),
    ):
        with pytest.raises(ValueError):
            latest(json.dumps({**data, **patch}))


def test_opt_in(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    menu = QMenu()
    check = ReleaseCheck(menu, settings)
    calls = []
    monkeypatch.setattr(check, "check", lambda: calls.append(1))
    check.scheduled()
    assert not calls and check.network is None
    check.toggle(True)
    assert calls == [1]
    import time

    settings.setValue("updates/last", int(time.time()))
    check.scheduled()
    assert calls == [1]


def test_cached_notification(tmp_path):
    from PySide6.QtWidgets import QPushButton

    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    settings.setValue("updates/tag", "v2.0.0")
    menu, button = QMenu(), QPushButton()
    check = ReleaseCheck(menu, settings, button)
    assert "v2.0.0" in button.toolTip()
    assert check.network is None
    check.display("v1.0.0")
    assert not button.toolTip()
