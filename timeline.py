"""Synchronised offline plots. Each viewport is reduced off the GUI thread."""

from bisect import bisect_left
from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import datetime
from threading import Event

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from analysis_engine import number
from replay import Timeline, stamp
from rotation import lines
from scope import Plot, MAX_CHANNELS, duration


class ChartIndex(Timeline):
    def __init__(self, path, stop):
        super().__init__(path, stop)
        try:
            self.db.execute("CREATE TABLE alerts(t REAL, title TEXT)")
            self.db.executemany("INSERT INTO alerts VALUES(?,?)", self.alerts(stop))
            self.db.execute("CREATE INDEX alerts_t ON alerts(t)")
            self.db.commit()
        except BaseException:
            self.close()
            raise

    def alerts(self, stop):
        path = self.path / "anomalies.txt"
        if path.is_file():
            for line in lines(path):
                if stop.is_set():
                    raise CancelledError()
                row = line.rstrip().split("\t", 3)
                if len(row) < 3 or row[2] == "Разрыв связи":
                    continue
                try:
                    t = datetime.fromisoformat(row[0]).timestamp()
                    stamp(t)
                except (ValueError, OSError, OverflowError):
                    continue
                self.start = min(self.start, t)
                self.end = max(self.end, t)
                yield t, " • ".join(row[1:])[:512]

    def adjacent_alert(self, at, forward):
        for op, direction in (
            [(">", "ASC"), ("<", "ASC")] if forward else [("<", "DESC"), (">", "DESC")]
        ):
            # Second pass wraps to the beginning/end of the session.
            row = self.db.execute(
                f"SELECT t FROM alerts WHERE t{op}? ORDER BY t {direction} LIMIT 1",
                (at,),
            ).fetchone()
            if row:
                return row[0]
        return at

    def project(self, left, right, names, wake, stop, columns=1000):
        """Keep first, min, max and last samples per column, in original order."""

        def pixel(t):
            return int((t - left) * columns / (right - left))

        alerts, gaps, edges = {}, {}, {}
        for (t,) in self.db.execute(
            "SELECT t FROM alerts WHERE t BETWEEN ? AND ? ORDER BY t", (left, right)
        ):
            if stop.is_set():
                raise CancelledError()
            alerts.setdefault(pixel(t), t)
        for t in self.breaks:
            if left <= t <= right:
                gaps[pixel(t)] = t
        samples = [(t, {}) for t in gaps.values()]
        for name in dict.fromkeys([*names, *([wake] if wake else [])]):
            draw = name in names
            old = None
            if name == wake:
                prior = self.db.execute(
                    "SELECT t,v FROM samples WHERE name=? AND t<? ORDER BY t DESC,rowid DESC LIMIT 1",
                    (name, left),
                ).fetchone()
                if prior:
                    old = (prior[0], number(prior[1]))
            bins = {}
            rows = self.db.execute(
                "SELECT t,v FROM samples WHERE name=? AND t BETWEEN ? AND ? ORDER BY t,rowid",
                (name, left, right),
            )
            for i, (t, text) in enumerate(rows):
                if stop.is_set():
                    raise CancelledError()
                value = number(text)
                col = pixel(t)
                if name == wake:
                    if (
                        old
                        and old[1] < value
                        and bisect_left(self.breaks, old[0])
                        == bisect_left(self.breaks, t)
                    ):
                        edges.setdefault(col, t)
                    old = (t, value)
                if not draw:
                    continue
                point = (i, t, value)
                if col not in bins:
                    bins[col] = [point] * 4
                else:
                    bucket = bins[col]
                    if value < bucket[1][2]:
                        bucket[1] = point
                    if value > bucket[2][2]:
                        bucket[2] = point
                    bucket[3] = point
            previous_segment = None
            for bucket in bins.values():
                for _, t, value in sorted(set(bucket)):
                    segment = bisect_left(self.breaks, t)
                    if previous_segment is not None and segment != previous_segment:
                        # Even several gaps inside one pixel must break the line.
                        samples.append((self.breaks[segment - 1], {}))
                    samples.append((t, {name: value}))
                    previous_segment = segment
        # A reading at the exact gap time belongs to the preceding segment.
        samples.sort(key=lambda pair: (pair[0], not pair[1]))
        return samples, (
            list(alerts.values()),
            list(edges.values()),
            list(gaps.values()),
        )


class Strips(Plot):
    def __init__(self, owner):
        super().__init__(owner)
        self.setToolTip(
            "Щёлкните для точного среза • колесо меняет масштаб • тяните для сдвига"
        )

    def render(self, p, s):
        if not s.samples or not s.names:
            p.drawText(self.rect(), Qt.AlignCenter, s.hint)
            return
        super().render(p, s)
        a, b = s.bounds()
        for times, color in zip(
            (*s.markers, [s.position]), ("#f05565", "#219fa7", "#ce8b20", "#8187e4")
        ):
            p.setPen(
                QPen(
                    QColor(color),
                    4 if times is s.markers[0] else 1.5,
                    Qt.DashLine if times is s.markers[2] else Qt.SolidLine,
                )
            )
            for t in times:
                if a <= t <= b:
                    x = 16 + (t - a) * (self.width() - 32) / (b - a)
                    p.drawLine(QPointF(x, 4), QPointF(x, self.height() - 30))

    def wheelEvent(self, event):
        self.scope.zoom(0.5 if event.angleDelta().y() > 0 else 2, self.ratio(event))

    def mousePressEvent(self, event):
        self.anchor = self.ratio(event)

    def mouseMoveEvent(self, event):
        pass

    def mouseReleaseEvent(self, event):
        s = self.scope
        if not s.index or not hasattr(self, "anchor"):
            return
        a, b = s.bounds()
        diff = self.anchor - self.ratio(event)
        if abs(diff) < 0.006:
            s.seek(a + self.anchor * (b - a))
        else:
            s.view(a + diff * (b - a), b - a)
        del self.anchor


class TimelineDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Интерактивная шкала • ProbeView")
        self.resize(1100, 640)
        self.index = None
        self.names = []
        self.samples = []
        self.cursors = {}
        self.trigger = None
        self.hint = "Откройте папку завершённой записи"
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.stop = Event()
        self.future = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.open_btn = QPushButton("Открыть сеанс…")
        self.open_btn.setObjectName("accent")
        self.open_btn.clicked.connect(self.choose)
        bar.addWidget(self.open_btn)
        self.info = QLabel("Время приёма на компьютере")
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        bar.addWidget(self.info, 1)
        layout.addLayout(bar)
        self.panel = QWidget()
        self.panel.setEnabled(False)
        controls = QHBoxLayout(self.panel)
        controls.setContentsMargins(0, 0, 0, 0)
        for title, action in [
            ("Весь сеанс", self.full),
            ("−", lambda: self.zoom(2)),
            ("+", lambda: self.zoom(0.5)),
            ("← Аномалия", lambda: self.jump(False)),
            ("Аномалия →", lambda: self.jump(True)),
        ]:
            button = QPushButton(title)
            button.clicked.connect(action)
            controls.addWidget(button)
        controls.addWidget(QLabel("Пробуждения ↑"))
        self.wake = QComboBox()
        self.wake.setMaximumWidth(195)
        self.wake.activated.connect(self.request)
        controls.addWidget(self.wake, 1)
        self.steps = QCheckBox("Ступени")
        self.steps.setChecked(True)
        controls.addWidget(self.steps)
        layout.addWidget(self.panel)
        center = QHBoxLayout()
        self.channels = QListWidget()
        self.channels.setMaximumWidth(210)
        self.channels.itemChanged.connect(self.select)
        center.addWidget(self.channels)
        self.plot = Strips(self)
        self.steps.toggled.connect(self.plot.update)
        center.addWidget(self.plot, 1)
        layout.addLayout(center, 1)
        layout.addWidget(
            QLabel(
                '<b style="color:#f05565">┃ Аномалия</b>　<b style="color:#219fa7">┃ Рост счётчика / флага</b>　<b style="color:#ce8b20">┆ Разрыв</b>　<b style="color:#8187e4">┃ Курсор</b>　　Время относительно начала записи'
            )
        )
        self.detail = QLabel(
            "Щелчок — срез • колесо — масштаб • перетаскивание — сдвиг • до шести каналов"
        )
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)

    def choose(self):
        path = QFileDialog.getExistingDirectory(
            self, "Папка сеанса", str(self.parent().base)
        )
        if path:
            self.load(path)

    def load(self, path):
        self.stop.set()
        if self.index:
            self.pool.submit(self.index.close)
        self.index = None
        self.names = []
        self.samples = []
        self.hint = "Строю временный индекс…"
        self.plot.update()
        self.panel.setEnabled(False)
        self.open_btn.setEnabled(False)
        self.channels.clear()
        self.detail.clear()
        self.info.setText(self.hint)
        self.stop = Event()
        self.future = self.pool.submit(ChartIndex, path, self.stop)
        self.timer.start(50)

    def poll(self):
        if not self.future or not self.future.done():
            return
        self.timer.stop()
        self.open_btn.setEnabled(True)
        task, self.future = self.future, None
        try:
            data = task.result()
        except Exception as error:
            self.info.setText(f"Ошибка • {error}")
            self.hint = "Не удалось показать запись"
            self.plot.update()
            return
        if not self.index:
            self.index = data
            self.axis_origin = data.start
            self.position = data.start
            self.wake.clear()
            self.wake.addItem("Не отмечать", None)
            self.names = data.names[:3]
            self.channels.blockSignals(True)
            for name in data.names:
                item = QListWidgetItem(name, self.channels)
                item.setCheckState(Qt.Checked if name in self.names else Qt.Unchecked)
                self.wake.addItem(name, name)
            self.channels.blockSignals(False)
            self.panel.setEnabled(True)
            self.full()
        else:
            self.samples, self.markers = data
            self.hint = (
                "Нет отсчётов в этом интервале"
                if self.names
                else "Выберите каналы слева"
            )
            self.plot.update()
            self.seek(self.position)

    def select(self, item):
        if item.checkState() == Qt.Checked:
            if len(self.names) >= MAX_CHANNELS:
                self.channels.blockSignals(True)
                item.setCheckState(Qt.Unchecked)
                self.channels.blockSignals(False)
                self.info.setText("Снимите отметку с одного из шести каналов")
                return
            self.names.append(item.text())
        else:
            self.names.remove(item.text())
        self.request()

    def full(self):
        self.view(self.index.start, self.index.end - self.index.start)

    def bounds(self):
        return self.left, self.right

    def zoom(self, scale, k=None):
        if not self.index:
            return
        span = self.right - self.left
        if k is None:
            k = (self.position - self.left) / span
        self.view(self.left + k * span * (1 - scale), span * scale)

    def view(self, start, span):
        index = self.index
        width = max(1e-6, min(span, index.end - index.start))
        self.left = max(index.start, min(start, index.end - width))
        self.right = self.left + width
        if self.right == self.left:
            self.right += 0.0001
        if not self.left <= self.position <= self.right:
            self.position = (self.left + self.right) / 2
        self.request()

    def request(self):
        self.stop.set()
        if self.future:
            self.future.cancel()
        self.stop = Event()
        self.samples = []
        self.detail.clear()
        self.hint = "Подготавливаю графики…"
        self.info.setText(self.hint)
        self.plot.update()
        self.future = self.pool.submit(
            self.index.project,
            self.left,
            self.right,
            tuple(self.names),
            self.wake.currentData(),
            self.stop,
        )
        self.timer.start(50)

    def seek(self, t):
        self.position = t
        if self.future:
            return
        index = self.index
        current = index.snapshot(t, self.names)
        values = "    ".join(
            f"{key} = {current[key][1]}" if key in current else f"{key} —"
            for key in self.names
        )
        titles = [
            r[0]
            for r in index.db.execute(
                "SELECT title FROM alerts WHERE t=? LIMIT 4", (t,)
            )
        ]
        if len(titles) == 4:
            titles[-1] = "Другие события в anomalies.txt"
        self.info.setText(
            f"{index.path.name}   •   {stamp(t)}   •   окно {duration(self.right - self.left)}"
        )
        self.detail.setText("\n".join([values, *titles]))
        self.plot.update()

    def jump(self, forward):
        if self.future:
            return
        self.position = self.index.adjacent_alert(self.position, forward)
        if self.left <= self.position <= self.right:
            self.seek(self.position)
        else:
            span = self.right - self.left
            self.view(self.position - span / 2, span)

    def done(self, result):
        self.timer.stop()
        self.stop.set()
        if self.index:
            self.pool.submit(self.index.close)
            self.index = None
        elif self.future:

            def cleanup(f):
                if not f.cancelled() and not f.exception():
                    f.result().close()

            self.future.add_done_callback(cleanup)
        self.future = None
        self.pool.shutdown(wait=False)
        super().done(result)
