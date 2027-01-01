"""Align saved ProbeView sessions by elapsed host time with bounded RAM."""

import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from sessions import files, gaps, records


@dataclass
class Stats:
    pairs: int = 0
    different: int = 0
    missing: int = 0
    extra: int = 0
    excluded: int = 0
    first: tuple | None = None
    first_unmatched: tuple | None = None
    max_dt: float = 0


def _load(db, side, path, stop):
    db.execute(f"create table {side}(name text,t integer,value text)")

    def data():
        for file in files(path):
            for i, (t, name, v) in enumerate(records(file)):
                if not i % 2048 and stop.is_set():
                    raise InterruptedError()
                # SQLite integers are signed int64. Preserve uint64 counters as text.
                yield name, round(t * 1e6), str(v)

    db.executemany(f"insert into {side} values(?,?,?)", data())
    origin, last = db.execute(f"select min(t),max(t) from {side}").fetchone()
    if origin is None:
        raise ValueError(f"Нет числовых данных в папке {path}")
    db.execute(f"create index idx_{side} on {side}(name,t)")
    channels = {n for (n,) in db.execute(f"select distinct name from {side}")}
    marks = sorted(round(t * 1e6) - origin for t in gaps(path))
    return origin, last - origin, channels, marks


def _series(db, side, key, origin, marks, stop):
    """Report gap ranges through the first recovered value of this channel."""
    previous = None
    j = 0
    for i, (ts, v) in enumerate(
        db.execute(f"select t,value from {side} where name=? order by t,rowid", (key,))
    ):
        if not i % 2048 and stop.is_set():
            raise InterruptedError()
        now = ts - origin
        if j < len(marks) and marks[j] <= now:
            previous = marks[j]
            while j < len(marks) and marks[j] <= now:
                j += 1
        yield now, float(v) if any(c in v for c in ".eE") else int(v), previous
        previous = None
    if j < len(marks):
        yield math.inf, None, marks[j]


def _match(a, b, window, limit):
    stats = Stats()
    end = (math.inf, None, None)
    x, y = next(a, end), next(b, end)
    while min(x[0], y[0]) < math.inf:
        # Never pair an observation with one across a known interruption.
        if y[2] is not None and y[2] <= x[0] < y[0]:
            stats.excluded += 1
            x = next(a, end)
        elif x[2] is not None and x[2] <= y[0] < x[0]:
            stats.excluded += 1
            y = next(b, end)
        elif x[0] + window < y[0] or (y[2] is not None and x[0] < y[2]):
            stats.missing += 1
            if stats.first_unmatched is None:
                stats.first_unmatched = (x[0], "нет в B")
            x = next(a, end)
        elif y[0] + window < x[0] or (x[2] is not None and y[0] < x[2]):
            stats.extra += 1
            if stats.first_unmatched is None:
                stats.first_unmatched = (y[0], "нет в A")
            y = next(b, end)
        else:
            stats.pairs += 1
            stats.max_dt = max(stats.max_dt, abs(y[0] - x[0]))
            if abs(y[1] - x[1]) > limit:
                stats.different += 1
                if stats.first is None:
                    stats.first = (x[0], x[1], y[0], y[1])
            x, y = next(a, end), next(b, end)
    return stats


def difference(name, point):
    ta, a, tb, b = point
    return f"{name}   A {ta / 1e6:.6f} с = {a}   B {tb / 1e6:.6f} с = {b}"


def compare(reference, candidate, tolerance=0, window_ms=50, stop=None):
    if any(v < 0 or not math.isfinite(v) for v in (tolerance, window_ms)):
        raise ValueError("Проверьте допуски")
    stop = stop or Event()
    db = sqlite3.connect("")  # temporary on-disk database, removed on close
    try:
        db.set_progress_handler(lambda: int(stop.is_set()), 10000)
        ta, da, ca, ga = _load(db, "a", reference, stop)
        tb, db_duration, cb, gb = _load(db, "b", candidate, stop)
        lines = [
            f"A   {reference}   •   {da / 1e6:.3f} с",
            f"B   {candidate}   •   {db_duration / 1e6:.3f} с",
            f"Допуск значения {tolerance:g}   •   окно ±{window_ms:g} мс   •   относительно первой числовой записи",
        ]
        for label, marks in (("A", ga), ("B", gb)):
            times = ", ".join(f"{m / 1e6:.3f}" for m in marks[:20])
            lines.append(
                f"Разрывы {label} • {len(marks)}"
                + (f"   время (с) {times}" if marks else "")
            )
        lines.extend(
            [
                "Только в A • " + (", ".join(sorted(ca - cb)) or "—"),
                "Только в B • " + (", ".join(sorted(cb - ca)) or "—"),
            ]
        )
        stats = {}
        for name in sorted(ca & cb):
            stats[name] = _match(
                _series(db, "a", name, ta, ga, stop),
                _series(db, "b", name, tb, gb, stop),
                round(window_ms * 1000),
                tolerance,
            )
        first = min(
            ((s.first[0], name, s.first) for name, s in stats.items() if s.first),
            default=None,
        )
        missing = min(
            (
                (s.first_unmatched[0], name, s.first_unmatched[1])
                for name, s in stats.items()
                if s.first_unmatched
            ),
            default=None,
        )
        lines.extend(
            [
                "",
                f"Общих каналов {len(stats)}   •   пар {sum(s.pairs for s in stats.values())}   •   расхождений значений {sum(s.different for s in stats.values())}",
            ]
        )
        if first:
            lines.append("Первое отличие • " + difference(first[1], first[2]))
        if missing:
            lines.append(
                f"Первая выборка без пары • {missing[1]}   {missing[0] / 1e6:.6f} с   {missing[2]}"
            )
        if not any(s.pairs for s in stats.values()):
            lines.append("Нет сопоставимых выборок. Проверьте имена и окно времени.")
        for name, s in stats.items():
            lines.extend(
                [
                    "",
                    f"{name}   •   пар {s.pairs}   •   отличаются {s.different}   •   макс. сдвиг {s.max_dt / 1000:.3f} мс",
                    f"Без пары в B {s.missing}   •   без пары в A {s.extra}   •   исключено при разрывах {s.excluded}",
                ]
            )
            if s.first:
                lines.append(difference(name, s.first))
        return "\n".join(lines)
    finally:
        db.close()


class CompareDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Сравнение сеансов")
        self.resize(880, 580)
        self.base = Path(parent.base)
        self.paths = []
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.stop = Event()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.finish)
        layout = QVBoxLayout(self)
        for label in ("A • Эталон", "B • Проверка"):
            row = QHBoxLayout()
            field = QLineEdit()
            self.paths.append(field)
            field.setReadOnly(True)
            button = QPushButton(label)
            button.setMinimumWidth(140)
            button.clicked.connect(lambda _, f=field: self.choose(f))
            row.addWidget(button)
            row.addWidget(field)
            layout.addLayout(row)
        row = QHBoxLayout()
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setDecimals(6)
        self.tolerance.setMaximum(1e12)
        self.window = QDoubleSpinBox()
        self.window.setDecimals(3)
        self.window.setMaximum(3600000)
        self.window.setValue(50)
        for title, field in (
            ("Допуск значения", self.tolerance),
            ("Окно ± мс", self.window),
        ):
            row.addWidget(QLabel(title))
            row.addWidget(field)
        self.start = QPushButton("Сравнить")
        self.start.clicked.connect(self.run)
        row.addWidget(self.start)
        self.export = QPushButton("Сохранить отчёт")
        self.export.clicked.connect(self.save)
        self.export.setEnabled(False)
        row.addWidget(self.export)
        layout.addLayout(row)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setPlaceholderText(
            "Выберите две папки записи. Выборки сравниваются попарно по времени компьютера от начала каждого сеанса."
        )
        layout.addWidget(self.report)

    def choose(self, field):
        path = QFileDialog.getExistingDirectory(
            self, "Папка сеанса ProbeView", str(self.base)
        )
        if path:
            field.setText(path)

    def run(self):
        if self.timer.isActive():
            self.stop.set()
            return
        if not all(f.text() for f in self.paths):
            self.report.setPlainText("Выберите обе папки.")
            self.export.setEnabled(False)
            return
        self.stop.clear()
        self.export.setEnabled(False)
        self.report.setPlainText("Индексирую и сравниваю журналы…")
        self.start.setText("Отменить")
        self.future = self.pool.submit(
            compare,
            *[f.text() for f in self.paths],
            self.tolerance.value(),
            self.window.value(),
            self.stop,
        )
        self.timer.start(100)

    def finish(self):
        if not self.future.done():
            return
        self.timer.stop()
        self.start.setText("Сравнить")
        try:
            self.report.setPlainText(self.future.result())
            self.export.setEnabled(True)
        except (OSError, ValueError, sqlite3.Error, OverflowError) as e:
            self.report.setPlainText(
                "Сравнение отменено" if self.stop.is_set() else str(e)
            )

    def save(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить отчёт",
            str(self.base / datetime.now().strftime("compare_%Y%m%d_%H%M%S.txt")),
            "Текст (*.txt)",
        )
        if path:
            try:
                Path(path).write_text(self.report.toPlainText(), encoding="utf-8")
            except OSError as e:
                QMessageBox.warning(self, "Ошибка записи", str(e))

    def done(self, result):
        self.timer.stop()
        self.stop.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().done(result)
