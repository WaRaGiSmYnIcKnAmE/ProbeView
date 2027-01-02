from main import Monitor, QApplication


def test_onboarding_recording_and_night(tmp_path):
    app = QApplication.instance() or QApplication([])
    w = Monitor()
    w.base = tmp_path
    try:
        w.resize(1280, 680)
        w.show()
        app.processEvents()
        assert w.height() <= 680
        assert not w.name.isEnabled() and "AXF" in w.variables.hint
        assert not w.search.isEnabled() and "SVD" in w.registers.hint
        assert not w.night_btn.isEnabled()
        w.demo.setChecked(True)
        assert w.demo_badge.isVisible() and w.night_btn.isEnabled()
        assert w.search.isEnabled() and w.name.isEnabled()
        assert not w.add_btn.isEnabled()
        w.name.setText("sensor")
        assert w.add_btn.isEnabled()
        w.connect_btn.click()
        w.pending.result(timeout=3)
        w.poll()
        assert not w.night_btn.isEnabled()
        assert "Отключить" in w.night_btn.toolTip()
        w.log_btn.click()
        assert w.log_btn.property("recording")
        assert w.demo_badge.isVisible()
        assert not w.add_btn.isEnabled()
        w.log_btn.click()
        assert w.device and not w.log and not w.log_btn.property("recording")
        assert w.add_btn.isEnabled()
    finally:
        w.close()
