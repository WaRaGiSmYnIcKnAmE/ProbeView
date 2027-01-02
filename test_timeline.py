from threading import Event
from time import sleep, monotonic
import pytest
from PySide6.QtWidgets import QWidget, QApplication
from timeline import TimelineDialog, ChartIndex


@pytest.fixture
def folder(tmp_path):
    def write(file, rows):
        (tmp_path / file).write_text(
            "".join(f"2026-03-01T10:00:{s:02d}+00:00\t{data}\n" for s, data in rows),
            encoding="utf-8",
        )

    write(
        "variables.txt",
        [(s, f"wake\ta\t{n}\tb") for s, n in [(0, 0), (1, 1), (2, 2), (4, 9), (5, 10)]],
    )
    write(
        "reg_GPIOA.txt", [(0, "IDR\ta\t0\tb"), (1, "IDR\ta\t1\tb"), (1, "IDR\ta\t0\tb")]
    )
    write(
        "anomalies.txt",
        [
            (2, "wake\tСкачок\tВне диапазона"),
            (3, "SWD\tРазрыв связи\tUSB"),
            (5, "wake\tПауза\t500 мс"),
        ],
    )
    return tmp_path


def test_reduced_window_preserves_pulses_and_breaks(folder):
    idx = ChartIndex(folder, Event())
    try:
        a = idx.start
        samples, (alerts, wakes, gaps) = idx.project(
            a, a + 6, idx.names, "wake", Event(), 1
        )
        assert [v["GPIOA.IDR"] for _, v in samples if "GPIOA.IDR" in v] == [0, 1, 0]
        assert (a + 3, {}) in samples
        assert gaps == [a + 3]
        assert len(wakes) == len(alerts) == 1
        _, (alerts, wakes, gaps) = idx.project(
            a + 1, a + 5, ["GPIOA.IDR"], "wake", Event()
        )
        assert wakes == [a + 1, a + 2, a + 5]
        assert alerts == [a + 2, a + 5]
        assert idx.adjacent_alert(a + 5, True) == a + 2
        assert idx.adjacent_alert(a + 2, False) == a + 5
        assert not idx.snapshot(a + 3.99)
    finally:
        idx.close()


def test_explore(folder):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    dialog = TimelineDialog(parent)

    def wait():
        deadline = monotonic() + 5
        while dialog.future:
            assert monotonic() < deadline
            app.processEvents()
            sleep(0.01)

    dialog.show()
    try:
        dialog.load(folder)
        wait()
        dialog.jump(True)
        assert "Скачок" in dialog.detail.text()
        dialog.zoom(0.5)
        wait()
        assert dialog.right - dialog.left == 2.5
        dialog.jump(True)
        wait()
        assert "Пауза" in dialog.detail.text()
        dialog.seek(dialog.index.start + 3)
        assert "wake —" in dialog.detail.text()
        dialog.full()
        dialog.load(folder)
        wait()
        assert dialog.samples
        assert not dialog.grab().isNull()
    finally:
        dialog.close()
        parent.close()
