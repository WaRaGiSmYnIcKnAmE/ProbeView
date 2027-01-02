"""Offline inspection of numeric ProbeView sessions; no access to the probe."""

from rotation import lines
from contextlib import closing
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, CancelledError
from datetime import datetime
from pathlib import Path
import sqlite3
from threading import Event
from time import monotonic

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sessions import files, gaps, records
from analysis_engine import number


def stamp(t):
    return datetime.fromtimestamp(t).isoformat(" ", timespec="microseconds")


class Timeline:
    """One temporary SQLite database per session. Build off-thread, then hand off to Qt."""

    def __init__(self, path, stop=None):
        self.path = Path(path)
        self.db = sqlite3.connect("", check_same_thread=False)
        try:
            self.db.executescript("""
                PRAGMA temp_store=FILE;
                PRAGMA cache_size=-8192;
                CREATE TABLE samples(t REAL, name TEXT, v TEXT);
            """)
            if stop is not None:
                self.db.set_progress_handler(lambda: int(stop.is_set()), 10000)
            self.names = set()

            def rows():
                for p in files(self.path):
                    for t, name, value in records(p):
                        if stop is not None and stop.is_set():
                            raise CancelledError()
                        self.names.add(name)
                        # SQLite INTEGER cannot represent all uint64_t values.
                        yield t, name, str(value)

            self.db.executemany("INSERT INTO samples VALUES(?,?,?)", rows())
            self.start, self.end = self.db.execute(
                "SELECT MIN(t), MAX(t) FROM samples"
            ).fetchone()
            if self.start is None:
                raise ValueError("В папке нет числовых измерений ProbeView")
            self.names = sorted(self.names)
            self.breaks = sorted(gaps(self.path))
            # Standalone fast capture can run with anomaly analysis disabled.
            events = self.path / "events.txt"
            if not self.breaks and events.is_file():
                with closing(lines(events)) as event_file:
                    for line in event_file:
                        fields = line.rstrip().split("\t", 2)
                        if len(fields) != 3 or not fields[2].startswith(
                            ("Разрыв связи", "Буфер МК • сброс")
                        ):
                            continue
                        try:
                            self.breaks.append(
                                datetime.fromisoformat(fields[0]).timestamp()
                            )
                        except (ValueError, OSError, OverflowError):
                            continue
                self.breaks.sort()
            if self.breaks:
                self.start = min(self.start, self.breaks[0])
                self.end = max(self.end, self.breaks[-1])
            self.db.executescript("""
                CREATE INDEX by_channel ON samples(name,t);
                CREATE INDEX by_time ON samples(t);
            """)
            self.db.set_progress_handler(None, 0)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.db.close()

    def snapshot(self, t, names=None):
        """Return the last measured (time, value) per channel after the last gap."""
        index = bisect_right(self.breaks, t)
        lower = self.breaks[index - 1] if index else float("-inf")
        result = {}
        for name in (self.names if names is None else names):
            row = self.db.execute(
                "SELECT t,v FROM samples WHERE name=? AND t>? AND t<=? "
                "ORDER BY t DESC, rowid DESC LIMIT 1",
                (name, lower, t),
            ).fetchone()
            if row:
                result[name] = (row[0], number(row[1]))
        return result

    def adjacent(self, t, forward):
        if forward:
            value = self.db.execute(
                "SELECT MIN(t) FROM samples WHERE t>?", (t,)
            ).fetchone()[0]
            return self.end if value is None else value
        value = self.db.execute(
            "SELECT MAX(t) FROM samples WHERE t<?", (t,)
        ).fetchone()[0]
        return self.start if value is None else value


class ReplayDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Машина времени • ProbeView")
        self.resize(960, 590)
        self.timeline = None
        self.future = None
        self.stop = Event()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.loading = QTimer(self)
        self.loading.timeout.connect(self.loaded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        bar = QHBoxLayout()
        self.open_btn = QPushButton("Открыть сеанс…")
        self.open_btn.setObjectName("accent")
        self.open_btn.clicked.connect(self.choose)
        bar.addWidget(self.open_btn)
        self.info = QLabel("Выберите папку с variables.txt или reg_*.txt")
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        bar.addWidget(self.info, 1)
        layout.addLayout(bar)
        self.panel = QWidget()
        self.panel.setEnabled(False)
        layout.addWidget(self.panel)
        controls = QVBoxLayout(self.panel)
        controls.setContentsMargins(0, 8, 0, 0)
        self.times = QLabel("А   —         Б   —")
        controls.addWidget(self.times)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1_000_000)
        self.slider.valueChanged.connect(self.scrub)
        self.slider.sliderPressed.connect(self.pause)
        controls.addWidget(self.slider)
        buttons = QHBoxLayout()
        controls.addLayout(buttons)
        self.play = QPushButton("Пуск")
        self.play.clicked.connect(self.toggle)
        buttons.addWidget(self.play)
        self.speed = QComboBox()
        for factor in (0.25, 1, 5, 20, 100, 1000):
            self.speed.addItem(f"× {factor}", factor)
        self.speed.setCurrentIndex(1)
        buttons.addWidget(self.speed)
        for label, callback in (
            ("‹ Назад", lambda: self.step(False)),
            ("Вперёд ›", lambda: self.step(True)),
            ("Зафиксировать А", self.pin),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(callback)
            buttons.addWidget(btn)
        self.breaks = QComboBox()
        self.breaks.activated.connect(self.jump_gap)
        buttons.addWidget(self.breaks, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Фильтр по имени")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        buttons.addWidget(self.search)
        self.state = QLabel("Значения на момент Б • время компьютера")
        controls.addWidget(self.state)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Канал", "А", "Б", "Б − А", "Возраст в Б, с"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        layout.addWidget(self.table, 1)
        layout.addWidget(
            QLabel(
                "Показано последнее измерение до выбранного момента включительно. После разрыва данные сбрасываются."
            )
        )

    def choose(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Папка сеанса", str(self.parent().base)
        )
        if folder:
            self.load(folder)

    def load(self, folder):
        if self.future:
            return
        self.pause()
        self.open_btn.setEnabled(False)
        self.panel.setEnabled(False)
        self.info.setText("Строю временный индекс журнала…")
        self.stop = Event()
        pool = ThreadPoolExecutor(max_workers=1)
        self.future = pool.submit(Timeline, folder, self.stop)
        pool.shutdown(wait=False)
        self.loading.start(100)

    def loaded(self):
        if not self.future.done():
            return
        self.loading.stop()
        self.open_btn.setEnabled(True)
        future, self.future = self.future, None
        try:
            timeline = future.result()
        except Exception as exc:
            self.info.setText(f"Ошибка открытия • {exc}")
            self.panel.setEnabled(self.timeline is not None)
            return
        if self.timeline:
            self.timeline.close()
        self.timeline = timeline
        self.panel.setEnabled(True)
        self.info.setText(
            f"{timeline.path.name}   •   Каналов {len(timeline.names)}   •   Длительность {timeline.end - timeline.start:.3f} с"
        )
        self.info.setToolTip(str(timeline.path))
        self.breaks.clear()
        self.breaks.addItem(f"Разрывы • {len(timeline.breaks)}")
        for t in timeline.breaks:
            self.breaks.addItem(stamp(t), t)
        self.breaks.setEnabled(bool(timeline.breaks))
        self.table.setRowCount(len(timeline.names))
        for i, k in enumerate(timeline.names):
            for j in range(5):
                self.table.setItem(i, j, QTableWidgetItem(k if j == 0 else ""))
        self.filter()
        self.a = self.b = timeline.start
        self.pin()

    def filter(self):
        query = self.search.text().casefold()
        for i in range(self.table.rowCount()):
            self.table.setRowHidden(
                i, query not in self.table.item(i, 0).text().casefold()
            )

    def pin(self):
        self.a = self.b
        self.reference = self.timeline.snapshot(self.a)
        self.seek(self.b)

    def step(self, forward):
        self.pause()
        self.seek(self.timeline.adjacent(self.b, forward))

    def jump_gap(self, i):
        if i:
            self.pause()
            self.seek(self.breaks.itemData(i))

    def scrub(self, pos):
        self.pause()
        t = self.timeline
        self.seek(t.start + (t.end - t.start) * pos / self.slider.maximum())

    def seek(self, at):
        t = self.timeline
        self.b = max(t.start, min(t.end, at))
        self.slider.blockSignals(True)
        self.slider.setValue(
            round(self.slider.maximum() * (self.b - t.start) / ((t.end - t.start) or 1))
        )
        self.slider.blockSignals(False)
        self.times.setText(
            f"А   {stamp(self.a)}          Б   {stamp(self.b)}          Δt   {self.b - self.a:+.6f} с"
        )
        current = t.snapshot(self.b)
        gap = bisect_right(t.breaks, self.b)
        text = f"Получено {len(current)} из {len(t.names)} каналов"
        if gap:
            text += f"   •   Последний разрыв {stamp(t.breaks[gap - 1])}"
        crossed = gap != bisect_right(t.breaks, self.a)
        if crossed:
            text += "   •   Разность через разрыв скрыта"
        self.state.setText(text)
        for i, key in enumerate(t.names):
            a = self.reference.get(key)
            b = current.get(key)
            diff = b[1] - a[1] if a and b and not crossed else None
            values = [
                a[1] if a else "—",
                b[1] if b else "—",
                diff if diff is not None else "—",
                f"{self.b - b[0]:.6f}" if b else "—",
            ]
            for j, value in enumerate(values, 1):
                cell = self.table.item(i, j)
                cell.setText(str(value))
                if j == 3:
                    cell.setBackground(
                        QColor(25, 190, 157, 60) if diff else QColor(Qt.transparent)
                    )
                if j < 3:
                    point = a if j == 1 else b
                    cell.setToolTip(stamp(point[0]) if point else "Нет данных")

    def pause(self):
        self.timer.stop()
        self.play.setText("Пуск")

    def toggle(self):
        if self.timer.isActive():
            self.pause()
            return
        if self.b == self.timeline.end:
            self.seek(self.timeline.start)
        self.last = monotonic()
        self.play.setText("Пауза")
        self.timer.start(50)

    def tick(self):
        now = monotonic()
        self.seek(self.b + (now - self.last) * self.speed.currentData())
        self.last = now
        if self.b >= self.timeline.end:
            self.pause()

    def done(self, result):
        self.pause()
        self.loading.stop()
        self.stop.set()
        if self.future:

            def cleanup(future):
                if not future.cancelled() and future.exception() is None:
                    future.result().close()

            self.future.add_done_callback(cleanup)
            self.future = None
        if self.timeline:
            self.timeline.close()
            self.timeline = None
        super().done(result)
