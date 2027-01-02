"""Offline wake cycle diagnostics. Never infer activity across missing data."""

from rotation import lines
from contextlib import closing
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from itertools import zip_longest
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from sessions import files, gaps, records


def interruptions(folder):
    stamps = set(gaps(folder))
    f = folder / "events.txt"
    if f.is_file():
        with closing(lines(f)) as events:
            for line in events:
                if "Разрыв связи" in line or "потеряно " in line:
                    try:
                        stamps.add(
                            datetime.fromisoformat(line.split("\t")[0]).timestamp()
                        )
                    except (ValueError, OSError, OverflowError):
                        pass
    return sorted(stamps)


def ticks(path):
    with closing(lines(path)) as f:
        if next(f, "").strip() != "seq\tms\thex":
            raise ValueError("Неизвестный формат trace.txt")
        for line in f:
            seq, ms, _ = line.strip().split("\t")
            seq, ms = int(seq), int(ms)
            if not (0 <= seq < 2**32 and 0 <= ms < 2**32):
                raise ValueError("Некорректная метка trace.txt")
            yield seq, ms


def points(file, key, trace):
    """Match one selected numeric field per firmware event, ignoring sibling fields."""
    data = ((t, v) for t, k, v in records(file) if k == key)
    cuts = interruptions(file.parent)
    prev_cut = prev_t = prev_tick = None
    seconds = 0.0
    paired = (
        zip_longest(data, ticks(file.parent / "trace.txt"))
        if trace
        else ((r, None) for r in data)
    )
    for row, tick in paired:
        if row is None or (trace and tick is None):
            raise ValueError(
                "Число записей канала и trace.txt различается. Отключите метки МК."
            )
        t, v = row
        cut = bisect_right(cuts, t)
        broken = prev_t is not None and (prev_cut != cut or t < prev_t)
        if trace and prev_tick:
            delta = (tick[1] - prev_tick[1]) % 2**32
            broken |= (tick[0] - prev_tick[0]) % 2**32 != 1 or delta > 2**31
            if not broken:
                seconds += delta / 1000
        if broken:
            yield None
        yield (seconds if trace else t, v)
        prev_cut, prev_t, prev_tick = cut, t, tick


@dataclass
class Stats:
    count: int = 0
    total: float = 0.0
    smallest: float = float("inf")
    largest: float = 0.0

    def add(self, v):
        self.count += 1
        self.total += v
        self.smallest = min(self.smallest, v)
        self.largest = max(self.largest, v)

    def show(self):
        if not self.count:
            return "нет полных интервалов"
        return f"{self.count} • среднее {self.total / self.count:.4f} с • мин. {self.smallest:.4f} с • макс. {self.largest:.4f} с"


def report(
    file, key, flag=False, period=8.0, tolerance=20.0, max_awake=0.1, trace=False
):
    periods, awake, sleep = Stats(), Stats(), Stats()
    last = edge = rise = None
    broken = down = skips = changes = short = long = over = readings = 0
    findings = []

    def warn(msg):
        if len(findings) < 100:
            findings.append(f"Выборка {readings} • {msg}")

    for sample in points(file, key, trace):
        if sample is None:
            broken += 1
            last = edge = rise = None
            warn("граница данных, сравнение прервано")
            continue
        t, v = sample
        readings += 1
        if flag and v not in (0, 1):
            raise ValueError("Флаг должен принимать значения 0 и 1")
        if not flag and (int(v) != v or v < 0):
            raise ValueError("Ожидается неотрицательный целый счётчик")
        if last is None:
            last = v
            continue
        if last == v:
            continue
        interval = rise
        if flag:
            if edge is not None:
                dt = t - edge
                if last == 1:
                    awake.add(dt)
                    if dt > max_awake + 1e-6:
                        over += 1
                        warn(f"бодрствование {dt:.4f} с")
                else:
                    sleep.add(dt)
            edge = t
            last = v
            if v == 0:
                continue
        else:
            delta = int(v) - int(last)
            last = v
            if delta < 0:
                down += 1
                warn("снижение счётчика, возможен сброс или переполнение")
                rise = None
                continue
            if delta > 1:
                skips += delta - 1
                warn(f"не наблюдалось значений счётчика • {delta - 1}")
                interval = None
        changes += 1
        if interval is not None:
            dt = t - interval
            periods.add(dt)
            if dt < period * (1 - tolerance / 100) - 1e-6:
                short += 1
                warn(f"раннее изменение через {dt:.4f} с")
            if dt > period * (1 + tolerance / 100) + 1e-6:
                long += 1
                warn(f"позднее изменение через {dt:.4f} с")
        rise = t

    if not readings:
        raise ValueError("Нет числовых выборок")
    lines = [
        f"{file.parent.name} • {key} • {'метки МК, мс' if trace else 'время приёма ПК'}",
        f"Ожидаемый период {period:g} с ± {tolerance:g} %",
        f"Выборок {readings} • наблюдаемых пробуждений {changes} • границ данных {broken}",
        f"Период • {periods.show()}",
        f"Ранних {short} • поздних {long}",
    ]
    if flag:
        lines.extend(
            [
                f"Сон • {sleep.show()}",
                f"Бодрствование • {awake.show()}",
                f"Дольше {max_awake * 1000:g} мс • {over}",
            ]
        )
    else:
        lines.extend(
            [
                f"Снижений {down} • пропущенных значений {skips}",
                "По одному счётчику длительность сна и бодрствования неизвестна.",
            ]
        )
    lines.append(
        "Показаны только наблюдаемые переходы. По пропускам нельзя доказать сбой МК."
    )
    if findings:
        lines += ["", "Первые отклонения и границы данных (до 100)", *findings]
    return "\n".join(lines)


def channels(folder):
    result = []
    for f in files(folder):
        keys = set()
        for _, k, _ in records(f):
            keys.add(k)
        result.extend((key, f) for key in sorted(keys))
    return result


class _Task(QThread):
    result = Signal(object)

    def __init__(self, parent, job):
        super().__init__(parent)
        self.job = job

    def run(self):
        try:
            self.result.emit(self.job())
        except (OSError,ValueError,OverflowError) as exc:
            self.result.emit(exc)


class SleepDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Циклы сна и пробуждения")
        self.resize(720, 580)
        self.root = parent.base
        self.worker = None
        layout = QVBoxLayout(self)
        self.folder = QPushButton("Выбрать папку сеанса…")
        self.folder.clicked.connect(self.open_folder)
        layout.addWidget(self.folder)
        form = QFormLayout()
        self.channel = QComboBox()
        self.channel.currentIndexChanged.connect(self.choose_time)
        form.addRow("Канал", self.channel)
        self.mode = QComboBox()
        self.mode.addItems(
            ["Счётчик пробуждений (+1)", "Флаг • 1 бодрствование, 0 сон"]
        )
        form.addRow("Значение", self.mode)

        def spin(title, v, low, high, unit):
            s = QDoubleSpinBox()
            s.setDecimals(3)
            s.setRange(low, high)
            s.setValue(v)
            s.setSuffix(unit)
            form.addRow(title, s)
            return s

        self.period = spin("Период между пробуждениями", 8, 0.001, 86400, " с")
        self.tolerance = spin("Допуск", 20, 0, 100, " %")
        self.duration = spin("Предел бодрствования", 100, 0.001, 86400000, " мс")
        self.mode.currentIndexChanged.connect(
            lambda i: self.duration.setEnabled(bool(i))
        )
        self.duration.setEnabled(False)
        self.clock = QComboBox()
        self.clock.addItem("Приём на ПК")
        form.addRow("Источник времени", self.clock)
        layout.addLayout(form)
        self.run_btn = QPushButton("Рассчитать")
        self.save_btn = QPushButton("Сохранить отчёт…")
        self.run_btn.clicked.connect(self.calculate)
        self.save_btn.clicked.connect(self.save)
        buttons = QHBoxLayout()
        for b in (self.run_btn, self.save_btn):
            b.setEnabled(False)
            buttons.addWidget(b)
        layout.addLayout(buttons)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText(
            "Выберите каталог завершённой записи. Для точных интервалов часы МК должны работать во сне."
        )
        layout.addWidget(self.output)

    def choose_time(self, *_):
        self.clock.clear()
        self.clock.addItem("Приём на ПК")
        data = self.channel.currentData()
        if (
            data
            and data[1].name == "variables.txt"
            and (data[1].parent / "trace.txt").is_file()
        ):
            self.clock.addItem("МК • trace.txt")
            self.clock.setCurrentIndex(1)

    def open_folder(self):
        directory = QFileDialog.getExistingDirectory(
            self, "Папка сеанса", str(self.root)
        )
        if directory:
            self.channel.clear()
            self.root = Path(directory)
            self.folder.setText(self.root.name + " • выбрать другой сеанс…")
            self.start(lambda: channels(self.root))

    def calculate(self):
        key, path = self.channel.currentData()
        args = (
            path,
            key,
            bool(self.mode.currentIndex()),
            self.period.value(),
            self.tolerance.value(),
            self.duration.value() / 1000,
            bool(self.clock.currentIndex()),
        )
        self.start(lambda: report(*args))

    def start(self, job):
        for widget in (self.folder, self.run_btn, self.save_btn):
            widget.setEnabled(False)
        self.output.setPlainText("Обработка журнала…")
        self.worker = _Task(self, job)
        self.destroyed.connect(self.worker.wait)
        self.worker.result.connect(self.show_result)
        self.worker.finished.connect(self.finished_job)
        self.worker.start()

    def finished_job(self):
        self.worker.deleteLater()
        self.worker = None
        self.folder.setEnabled(True)
        self.run_btn.setEnabled(bool(self.channel.count()))

    def show_result(self, result):
        if isinstance(result, Exception):
            self.output.setPlainText(str(result))
        elif isinstance(result, list):
            for key, path in result:
                self.channel.addItem(key, (key, path))
            self.output.setPlainText(
                "Выберите канал и способ интерпретации"
                if result
                else "Числовые каналы не найдены"
            )
        else:
            self.output.setPlainText(result)
            self.save_btn.setEnabled(True)

    def save(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить отчёт",
            str(self.root / "sleep_report.txt"),
            "Текст (*.txt)",
        )
        if path:
            try:
                Path(path).write_text(self.output.toPlainText(), encoding="utf-8")
            except OSError as e:
                QMessageBox.warning(self, "Ошибка", str(e))

    def done(self, result):
        if self.worker:
            self.worker.wait()
        super().done(result)
