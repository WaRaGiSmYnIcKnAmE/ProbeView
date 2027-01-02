"""A non-blocking, read-only view over the monitor's live sample history."""

import math
from bisect import bisect_left

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

MAX_CHANNELS = 6


def edge(samples, name, threshold, rising, since):
    """Check all new samples, including pulses shorter than one UI frame."""
    previous = None
    for stamp, values in samples:
        if not values:
            previous = None
            continue
        if name not in values:
            continue
        current = values[name]
        if not math.isfinite(current):
            previous = None
            continue
        if stamp > since and previous is not None:
            if (
                previous < threshold <= current
                if rising
                else previous > threshold >= current
            ):
                return stamp
        previous = current
    return None


def nearest(points, when):
    i = bisect_left(points, (when,))
    candidates = points[max(0, i - 1) : i + 1]
    return min(candidates, key=lambda p: abs(p[0] - when), default=None)


def duration(seconds):
    if abs(seconds) >= 1:
        return f"{seconds:.5g} с"
    if abs(seconds) >= 0.001:
        return f"{seconds * 1000:.5g} мс"
    return f"{seconds * 1e6:.5g} мкс"


class Plot(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.scope = owner
        self.setMinimumSize(520, 360)
        self.setCursor(Qt.CrossCursor)
        self.setToolTip(
            "Колесо • масштаб   ЛКМ / ПКМ • курсоры A / B   Перетаскивание • сдвиг"
        )

    def paintEvent(self, event):
        scope = self.scope
        p = QPainter(self)
        try:
            self.render(p, scope)
        finally:
            p.end()

    def render(self, p, s):
        dark = s.parent().theme.isChecked() if hasattr(s.parent(), "theme") else True
        field, grid, text = (
            ("#111821", "#293547", "#adc0d6")
            if dark
            else ("#ffffff", "#dce4ec", "#395673")
        )
        colors = (
            ("#24d6b1", "#68a8ff", "#ffc56c", "#cf9cff", "#ff889c", "#82ddff")
            if dark
            else ("#007e69", "#195db2", "#a75c00", "#8346b8", "#bb294d", "#007488")
        )
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(field))
        p.drawRoundedRect(self.rect(), 9, 9)
        p.setBrush(Qt.NoBrush)
        p.setPen(QColor(text))
        if not s.names or not s.samples:
            p.drawText(
                self.rect(),
                Qt.AlignCenter,
                "Выберите канал"
                if s.samples
                else "Ожидание данных • подключите МК или включите деморежим",
            )
            return
        left, right = s.bounds()
        h = (self.height() - 52) / len(s.names)
        width = self.width() - 32

        def x(t):
            return 16 + (t - left) * width / (right - left)

        origin_time = getattr(s, "axis_origin", s.trigger)
        for i in range(11):
            xpos = 16 + i * width / 10
            p.setPen(QColor(grid))
            p.drawLine(QPointF(xpos, 24), QPointF(xpos, self.height() - 30))
            if i % 2 == 0:
                p.setPen(QColor(text))
                label = duration(
                    (right - left) * (i / 10 - 1)
                    + (right - origin_time if origin_time is not None else 0)
                )
                origin = min(
                    max(xpos - p.fontMetrics().horizontalAdvance(label) / 2, 4),
                    self.width() - p.fontMetrics().horizontalAdvance(label) - 4,
                )
                p.drawText(QPointF(origin, self.height() - 9), label)
        for index, name in enumerate(s.names):
            top = 24 + index * h
            color = QColor(colors[index])
            p.setPen(QColor(grid))
            for ratio in (0, 0.5, 1):
                y = top + ratio * h
                p.drawLine(QPointF(16, y), QPointF(width + 16, y))
            points = [
                (t, v[name])
                for t, v in s.samples
                if left <= t <= right and name in v and math.isfinite(v[name])
            ]
            p.setPen(color)
            p.drawText(
                QPointF(19, top + 15),
                p.fontMetrics().elidedText(name, Qt.ElideRight, int(width * 0.46)),
            )
            if not points:
                continue
            values = [v for t, v in points]
            lo, hi = min(values), max(values)
            if s.steps.isChecked() and lo >= 0 and hi <= 1:
                lo, hi = 0, 1
            header = f"min {lo:.5g}    max {hi:.5g}    {values[-1]:.6g}"
            if s.cursors:
                data = {key: nearest(points, t)[1] for key, t in s.cursors.items()}
                header = "    ".join(f"{key} {v:.6g}" for key, v in data.items())
                if len(data) == 2:
                    header += f"    Δ {data['B'] - data['A']:.6g}"
            p.drawText(
                QRectF(16 + width * 0.47, top, width * 0.53, 19),
                Qt.AlignRight | Qt.AlignVCenter,
                header,
            )
            path = QPainterPath()
            prior = None
            p.setPen(QPen(color, 1.6))
            for t, row in s.samples:
                if not left <= t <= right:
                    continue
                if not row or (name in row and not math.isfinite(row[name])):
                    prior = None
                    continue
                if name not in row:
                    continue
                value = row[name]
                ratio = 0.5 if hi == lo else (value - lo) / (hi - lo)
                point = QPointF(x(t), top + 20 + (h - 26) * (1 - ratio))
                if prior is None:
                    path.moveTo(point)
                    p.drawPoint(point)
                else:
                    if s.steps.isChecked():
                        path.lineTo(point.x(), prior.y())
                    path.lineTo(point)
                prior = point
            p.setRenderHint(QPainter.Antialiasing, True)
            p.drawPath(path)
        markers = dict(s.cursors)
        if s.trigger is not None:
            markers["T"] = s.trigger
        for key, t in markers.items():
            if left <= t <= right:
                p.setPen(
                    QPen(QColor("#f58555" if key == "T" else text), 1, Qt.DashLine)
                )
                p.drawLine(QPointF(x(t), 19), QPointF(x(t), self.height() - 29))
                p.drawText(QPointF(x(t) + 1, 15), key)

    def ratio(self, event):
        return min(1, max(0, (event.position().x() - 16) / (self.width() - 32)))

    def wheelEvent(self, event):
        s = self.scope
        if not s.samples:
            return
        a, b = s.bounds()
        k = self.ratio(event)
        s.freeze()
        s.span = max(
            1e-6, min(86400, (b - a) * (0.7 if event.angleDelta().y() > 0 else 1 / 0.7))
        )
        s.end = a + k * (b - a) + (1 - k) * s.span
        self.update()

    def mousePressEvent(self, event):
        s = self.scope
        if not s.samples:
            return
        a, b = s.bounds()
        s.freeze()
        self.start = self.ratio(event)
        self.start_end = b
        self.drag = False

    def mouseMoveEvent(self, event):
        if not hasattr(self, "start"):
            return
        diff = self.start - self.ratio(event)
        if abs(diff) > 0.006 or self.drag:
            self.drag = True
            self.scope.end = self.start_end + diff * self.scope.span
            self.update()

    def mouseReleaseEvent(self, event):
        if not hasattr(self, "start"):
            return
        s = self.scope
        if not self.drag:
            s.cursors["B" if event.button() == Qt.RightButton else "A"] = (
                self.start_end - (1 - self.start) * s.span
            )
            s.describe()
            self.update()
        del self.start


class ScopeDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Осциллограф • ProbeView")
        self.resize(1150, 660)
        self.samples = []
        self.names = []
        self.known = set()
        self.end = 0
        self.span = 10
        self.cursors = {}
        self.trigger = None
        self.armed = None
        self.frozen = False
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.source = QComboBox()
        self.source.setMinimumWidth(115)
        self.source.setMaximumWidth(195)
        self.direction = QComboBox()
        self.direction.addItems(["Фронт ↑", "Спад ↓"])
        self.level = QDoubleSpinBox()
        self.level.setDecimals(5)
        self.level.setRange(-1e15, 1e15)
        self.level.setValue(0.5)
        self.level.setFixedWidth(126)
        self.window_size = QComboBox()
        for span in (0.001, 0.01, 0.1, 1, 5, 10, 30, 60, 300, 3600):
            self.window_size.addItem(duration(span), span)
        self.window_size.setCurrentIndex(5)
        self.window_size.currentIndexChanged.connect(self.scale)
        self.arm = QPushButton("Ждать")
        self.arm.clicked.connect(self.toggle_arm)
        self.pause = QPushButton("Пауза")
        self.pause.setObjectName("accent")
        self.pause.clicked.connect(self.toggle_pause)
        for w in (
            QLabel("Триггер"),
            self.source,
            self.direction,
            self.level,
            self.arm,
            QLabel("Окно"),
            self.window_size,
            self.pause,
        ):
            controls.addWidget(w)
        layout.addLayout(controls)
        body = QHBoxLayout()
        side = QVBoxLayout()
        side.addWidget(QLabel("Каналы • до 6"))
        self.channels = QListWidget()
        self.channels.setMaximumWidth(200)
        self.channels.itemChanged.connect(self.choose)
        side.addWidget(self.channels)
        self.steps = QCheckBox("Ступени")
        side.addWidget(self.steps)
        clear = QPushButton("Снять курсоры")
        clear.clicked.connect(self.clear)
        side.addWidget(clear)
        body.addLayout(side)
        self.plot = Plot(self)
        self.steps.toggled.connect(lambda: self.plot.update())
        body.addWidget(self.plot, 1)
        layout.addLayout(body, 1)
        self.info = QLabel()
        layout.addWidget(self.info)
        layout.addWidget(
            QLabel(
                "Колесо • масштаб      Перетаскивание • сдвиг      ЛКМ / ПКМ • A / B      Пауза останавливает только график"
            )
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start(75)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def bounds(self):
        return self.end - self.span, self.end

    def scale(self):
        self.span = self.window_size.currentData()
        self.plot.update()

    def choose(self, item):
        if item.checkState() == Qt.Checked:
            if len(self.names) >= MAX_CHANNELS:
                item.setCheckState(Qt.Unchecked)
                return
            self.names.append(item.text())
            self.source.addItem(item.text())
        elif item.text() in self.names:
            self.names.remove(item.text())
            self.source.removeItem(self.source.findText(item.text(), Qt.MatchExactly))
        self.describe()
        self.plot.update()

    def clear(self):
        self.cursors.clear()
        self.describe()
        self.plot.update()

    def describe(self):
        state = (
            "Пауза" if self.frozen else ("Жду пересечение" if self.armed else "Поток")
        )
        if self.trigger is not None:
            state += " • T в момент пересечения"
        notes = (
            f"{state}    •    В буфере {len(self.samples)}    •    Независимые шкалы Y"
        )
        if len(self.cursors) == 2:
            notes += "    •    Δt " + duration(self.cursors["B"] - self.cursors["A"])
        self.info.setText(notes)
        self.pause.setText("Продолжить" if self.frozen else "Пауза")
        self.arm.setText("Отменить" if self.armed else "Ждать")
        self.arm.setEnabled(bool(self.names))
        for w in (self.source, self.direction, self.level, self.channels):
            w.setEnabled(not self.armed)

    def freeze(self):
        self.frozen = True
        self.armed = None
        self.describe()

    def toggle_pause(self):
        if self.frozen:
            self.frozen = False
            self.trigger = None
            self.scale()
            self.clear()
            self.refresh()
        else:
            self.freeze()

    def toggle_arm(self):
        if self.armed:
            self.armed = None
        else:
            if self.frozen:
                self.toggle_pause()
            self.armed = (
                self.source.currentText(),
                self.level.value(),
                self.direction.currentIndex() == 0,
                self.end,
            )
        self.describe()

    def refresh(self):
        if self.frozen:
            return
        self.samples = list(self.parent().live.samples())
        if self.samples:
            self.end = self.samples[-1][0]
            for t, row in self.samples:
                for key in row:
                    if key not in self.known:
                        self.known.add(key)
                        item = QListWidgetItem(key)
                        item.setToolTip(key)
                        item.setCheckState(Qt.Unchecked)
                        self.channels.addItem(item)
                        if len(self.known) <= 2:
                            item.setCheckState(Qt.Checked)
            if self.armed:
                self.trigger = edge(self.samples, *self.armed)
                if self.trigger is not None:
                    self.end = self.trigger + min(
                        self.span * 0.25, self.end - self.trigger
                    )
                    self.freeze()
        self.describe()
        self.plot.update()
