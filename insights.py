"""Rank evidence in a closed session with bounded memory."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import time
import zlib

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QMessageBox,
)
from rotation import lines

GAP = "Разрыв связи"
RESET = "Счётчик мог переполниться или начать отсчёт заново. Сверьте его разрядность и сохранённые флаги сброса RCC."
LIMIT = "Сверьте единицы измерения и допустимые значения для этого режима. Сравните с независимым измерением."
JUMP = "Возможно, опрос пропустил промежуточные значения. Сравните с номерами событий в буфере МК."
ADVICE = {
    "HardFault": (
        5,
        "Процессор вошёл в исключение. Если есть снимок, откройте разбор HardFault и проверьте адрес возврата по AXF.",
    ),
    "Некорректное число": (
        4,
        "Проверьте тип в AXF, инициализацию и деление на ноль. Сопоставьте HEX с форматом числа.",
    ),
    "Снижение счётчика": (4, RESET),
    "Возможный сброс": (4, RESET),
    "Значение вне списка Keil": (
        4,
        "Сверьте перечисление в текущей сборке. Проверьте соответствие AXF прошивке и все места записи поля.",
    ),
    GAP: (
        4,
        "Возможны сон или потеря SWD. Сверьте время с пробуждениями, проверьте питание, кабель и частоту SWD.",
    ),
    "Выше максимума": (3, LIMIT),
    "Ниже минимума": (3, LIMIT),
    "Пауза": (
        3,
        "Переменная могла оставаться постоянной во сне. Сравните порог с периодом пробуждений и проверьте счётчик активности.",
    ),
    "Скачок": (3, JUMP),
    "Необычный скачок": (2, JUMP),
    "Новый переход": (
        2,
        "Возможно, режим не попал в обучение. Сверьте переход с допустимыми состояниями автомата.",
    ),
    "Раннее изменение": (
        2,
        "Сравните время ПК с метками МК. После задержки чтения несколько событий могут прийти подряд.",
    ),
    "Условие": (
        0,
        "Сработал ваш триггер. Сверьте выражение с контекстом события, это может быть штатный режим.",
    ),
}


def explain(folder, seconds=None):
    folder = Path(folder)
    path = folder / "anomalies.txt"
    if not path.exists():
        return "Нет anomalies.txt. Проверьте, что выбрали папку конкретной записи и включили анализ."
    groups = {}
    notes = []
    previous = None
    bad = 0
    total = 0
    start = time.monotonic()
    try:
        for i, line in enumerate(lines(path)):
            if seconds is not None and time.monotonic() - start >= seconds:
                notes.append(
                    "Показана только часть журнала. Откройте «Разбор сеанса» для полного расчёта."
                )
                break
            if i == 0 and line.startswith("time\tchannel\ttype\t"):
                continue
            try:
                stamp, key, kind, reason = line.rstrip("\r\n").split("\t", 3)
                when = datetime.fromisoformat(stamp)
                if not key or not kind:
                    raise ValueError
            except ValueError:
                bad += 1
                previous = None
                continue
            if (key, kind) not in groups:
                if len(groups) >= 4096 or len(key) > 512 or len(kind) > 128:
                    notes.append(
                        "Слишком много групп или слишком длинное имя. Разобрано только начало журнала."
                    )
                    break
                groups[key, kind] = dict(
                    first=stamp, example=reason[:280], count=0, before="", pairs=0
                )
            p = groups[key, kind]
            total += 1
            p["count"] += 1
            p["last"] = stamp
            if previous and kind != GAP:
                t, prior, typ = previous
                if (
                    prior != key
                    and typ != GAP
                    and (when.tzinfo is None) == (t.tzinfo is None)
                    and 0 <= (when - t).total_seconds() <= 1
                ):
                    label = f"{prior} • {typ}"
                    if not p["before"]:
                        p["before"] = label
                    if label == p["before"]:
                        p["pairs"] += 1
            previous = when, key, kind
    except (OSError, EOFError, zlib.error, ValueError) as error:
        notes.append(f"Чтение прервано. Данные неполные • {error}")
    if bad:
        notes.append(f"Пропущено повреждённых строк • {bad}")
    if (folder / "disk_stop.txt").exists():
        notes.append(
            "Запись остановлена из-за состояния диска. Откройте disk_stop.txt."
        )
    if any(kind == GAP for _, kind in groups):
        notes.append(
            "Есть разрывы связи. Что происходило в эти интервалы, по журналу определить нельзя."
        )
    out = ["С чего начать проверку", *notes, f"Записей {total} • групп {len(groups)}"]
    if not groups:
        return "\n".join(
            out
            + [
                "Нет пригодных для разбора срабатываний. Это не гарантирует, что ошибок не было."
            ]
        )
    out.append(
        "Сначала идут более серьёзные признаки, затем повторяющиеся соседства и частые срабатывания. Это порядок проверки, а не вероятность причины."
    )

    def score(key):
        p = groups[key]
        return ADVICE.get(key[1], (1,))[0], p["pairs"] >= 2, p["count"]

    for i, (key, kind) in enumerate(sorted(groups, key=score, reverse=True)[:12], 1):
        p = groups[key, kind]
        out.extend(
            [
                "",
                f"{i}. {key} • {kind} × {p['count']}",
                f"Первое срабатывание {p['first']} • {p['example']}",
            ]
        )
        if p["count"] > 1:
            out.append(f"Последнее {p['last']}")
        if p["pairs"] >= 2:
            out.append(
                f"Рядом в журнале встречалось «{p['before']}» • {p['pairs']} раз в пределах 1 с по часам ПК. Связь между событиями не доказана."
            )
        out.append(
            ADVICE.get(
                kind,
                (
                    1,
                    "Проверьте исходную запись в anomalies.txt и контекст в папке Anomaly_*.",
                ),
            )[1]
        )
    if len(groups) > 12:
        out.append("Показаны первые 12 групп. Остальные смотрите в anomalies.txt.")
    return "\n".join(out)


class InsightsDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Разбор сеанса")
        self.resize(720, 550)
        box = QVBoxLayout(self)
        self.choose = QPushButton("Выбрать папку сеанса…")
        self.choose.clicked.connect(self.open_folder)
        box.addWidget(self.choose)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setPlainText(
            "Выберите завершённую запись с файлом anomalies.txt. Для ночного дежурства откройте папку нужного отрезка внутри Night_*."
        )
        box.addWidget(self.view)
        self.save = QPushButton("Сохранить отчёт…")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.export)
        box.addWidget(self.save)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    def open_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Папка завершённой записи", str(self.parent().base)
        )
        if not folder:
            return
        self.choose.setEnabled(False)
        self.save.setEnabled(False)
        self.view.setPlainText("Читаю журнал…")
        pool = ThreadPoolExecutor(max_workers=1)
        self.job = pool.submit(explain, folder)
        pool.shutdown(wait=False)
        self.timer.start(100)

    def poll(self):
        if self.job.done():
            self.timer.stop()
            self.choose.setEnabled(True)
            try:
                self.view.setPlainText(self.job.result())
                self.save.setEnabled(True)
            except Exception as error:
                self.view.setPlainText(f"Не удалось прочитать журнал • {error}")

    def export(self):
        target, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отчёт", "insights.txt", "Текст (*.txt)"
        )
        if target:
            try:
                Path(target).write_text(self.view.toPlainText(), encoding="utf-8")
            except OSError as error:
                QMessageBox.warning(self, "Не удалось сохранить", str(error))
