"""Prioritise checks from ProbeView evidence without treating timing as causality."""

from datetime import datetime
import json
import math
from pathlib import Path
import re

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from analysis_engine import number


def _lines(path, limit):
    if not path.is_file():
        return
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for i, line in enumerate(stream):
            if i >= limit:
                break
            yield line.rstrip("\r\n").split("\t")


def _json(path):
    if not path.is_file() or path.stat().st_size > 2_000_000:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _time(stamp):
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _changes(folder, trigger):
    previous = {}
    changes = {}
    for parts in _lines(folder / "before.txt", 20000):
        if len(parts) != 5:
            continue
        stamp, key, _, value, _ = parts
        t = _time(stamp)
        if t is None or t >= trigger or t < trigger - 60:
            continue
        try:
            v = number(value)
            if not math.isfinite(v):
                continue
        except (ValueError, OverflowError):
            continue
        last = previous.get(key)
        if last and t < last[0]:
            continue
        if last and v != last[1]:
            changes[key] = (trigger - t, last[1], v)
        previous[key] = (t, v)
    return changes


def explain(folder: Path) -> str:
    folder = Path(folder)
    events = [
        p
        for p in _lines(folder / "report.txt", 100)
        if len(p) == 4 and _time(p[0]) is not None
    ]
    if not events:
        return "Нет событий с корректной меткой времени в report.txt."
    first = events[0]
    trigger = _time(first[0])
    facts = [" • ".join(event) for event in events[:12]]
    ranked = {}

    def suggest(priority, reason):
        ranked[reason] = max(priority, ranked.get(reason, 0))

    rules = _json(folder.parent / "rules.json").get("rules", {})
    keil = set()
    for _, key, kind, _ in events:
        rule = rules.get(key) if isinstance(rules, dict) else None
        if isinstance(rule, dict) and isinstance(rule.get("origins"), list):
            keil.update(str(line) for line in rule["origins"][:10])
        if kind in ("Снижение счётчика", "Возможный сброс"):
            suggest(
                80,
                f"{key} мог обнулиться при перезапуске или переполнении. Сверьте разрядность, стартовое значение и флаги сброса RCC.",
            )
        elif kind == "HardFault":
            suggest(
                100,
                "Проверьте исключение HardFault. Откройте снимок CPU в инструменте разбора исключений.",
            )
        elif kind == "Пауза":
            suggest(
                70,
                f"{key} мог перестать обновляться из-за сна или ожидания периферии. Сопоставьте счётчик пробуждений и период опроса.",
            )
        elif kind in ("Значение вне списка Keil", "Новый переход"):
            suggest(
                65,
                f"Для {key} проверьте переходы автомата и соответствие AXF. Опрос мог пропустить промежуточное состояние.",
            )
        elif kind in (
            "Скачок",
            "Необычный скачок",
            "Некорректное число",
            "Выше максимума",
            "Ниже минимума",
        ):
            suggest(
                55,
                f"Сверьте тип, единицы и исходные байты {key}. Проверьте места записи и согласованность чтения.",
            )
    facts.extend(f"Правило Keil • {source}" for source in sorted(keil)[:10])
    changes = _changes(folder, trigger)
    recent = []
    for key, (delay, old, new) in changes.items():
        name = key.upper()
        control = bool(
            re.match(r"^(RCC|PWR|DMA\d*|ADC\d*|TIM\d+|IWDG|WWDG|EXTI)\.", name)
        )
        extra = ""
        if control and isinstance(old, int) and isinstance(new, int):
            extra = f" • изменённые биты 0x{old ^ new:X}"
        line = f"−{delay * 1000:.2f} мс • {key} • {old} → {new}{extra}"
        if control and (
            name in ("RCC.CSR", "RCC.RSR")
            or "ENR" in name
            or name.endswith((".ISR", ".SR", ".CR"))
        ):
            if name in ("RCC.CSR", "RCC.RSR"):
                hint = "сверьте флаги сброса с документацией конкретного МК и моментом их очистки"
            elif "ENR" in name:
                hint = "проверьте, не отключилось ли тактирование нужного блока"
            else:
                hint = "проверьте изменившиеся биты состояния или управления по документации МК"
            suggest(60 + max(0, 20 - delay), f"{line} • {hint}.")
        recent.append((delay, line))
    facts.append("Последние изменения перед первым событием по времени приёма на ПК")
    facts.extend(line for _, line in sorted(recent)[:8])
    if not changes:
        facts.append("В доступной предыстории нет различимых изменений.")
    cpu = list(sorted(folder.glob("CPU_*/cpu.json")))[:4]
    if (folder / "cpu.json").is_file():
        cpu.append(folder / "cpu.json")
    for path in cpu:
        data = _json(path)
        regs = data.get("registers", {})
        fault = data.get("fault", {})
        if not isinstance(regs, dict) or not isinstance(fault, dict):
            continue
        pc = regs.get("PC")
        if isinstance(pc, int):
            facts.append(f"Снимок после события • {path.parent.name} • PC 0x{pc:08X}")
        for key in ("HFSR", "CFSR"):
            bits = fault.get(key)
            if isinstance(bits, int) and bits:
                facts.append(f"{path.parent.name} • {key} = 0x{bits:08X}")
                suggest(
                    95,
                    "Флаги исключений могли сохраниться с предыдущего сбоя. Проверьте кадр стека и значения HFSR/CFSR.",
                )
    guesses = [s for s in sorted(ranked, key=lambda s: (-ranked[s], s))[:6]]
    if not guesses:
        guesses = [
            "Данных недостаточно. Добавьте канал состояния и источник пробуждения."
        ]
    return "\n".join(
        [
            folder.name,
            "",
            "НАБЛЮДЕНИЯ",
            *facts,
            "",
            "ГИПОТЕЗЫ • ПО ПРИОРИТЕТУ ПРОВЕРКИ",
            *(f"{i}. {s}" for i, s in enumerate(guesses, 1)),
            "",
            "Приоритет учитывает вид сигнала, тип события и близость изменения ко времени приёма. Совпадение по времени не доказывает причинную связь. Для буфера МК проверьте интервалы по trace.txt.",
        ]
    )


class CauseDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Возможные причины аномалий")
        self.resize(900, 620)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        open_button = QPushButton("Открыть сеанс…")
        self.choose = QComboBox()
        self.export = QPushButton("Сохранить отчёт…")
        self.export.setEnabled(False)
        row.addWidget(open_button)
        row.addWidget(self.choose, 1)
        row.addWidget(self.export)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setPlaceholderText(
            "Выберите папку сеанса или отдельную папку Anomaly_*."
        )
        layout.addWidget(self.body)
        open_button.clicked.connect(self.open_folder)
        self.choose.currentIndexChanged.connect(self.render)
        self.export.clicked.connect(self.save)

    def open_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, "Папка сеанса или события", str(self.parent().base)
        )
        if not path:
            return
        root = Path(path)
        folders = (
            [root]
            if (root / "report.txt").is_file()
            else sorted(
                p for p in root.glob("Anomaly_*") if (p / "report.txt").is_file()
            )
        )
        self.choose.clear()
        if not folders:
            self.body.setPlainText("В выбранной папке нет отчётов об аномалиях.")
            self.export.setEnabled(False)
        for folder in folders:
            self.choose.addItem(folder.name, str(folder))

    def render(self, index):
        if index < 0:
            return
        try:
            self.body.setPlainText(explain(Path(self.choose.itemData(index))))
            self.export.setEnabled(True)
        except OSError as e:
            self.body.setPlainText(str(e))
            self.export.setEnabled(False)

    def save(self):
        name, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить отчёт",
            f"{self.choose.currentText()}_analysis.txt",
            "Текст (*.txt)",
        )
        if not name:
            return
        try:
            Path(name).write_text(self.body.toPlainText(), encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "Ошибка сохранения", str(e))
