"""ELF allocation map and guard checks over already sampled integer variables."""

import json
from datetime import datetime
from pathlib import Path

from elftools.elf.elffile import ELFFile
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


def region(address, size):
    end = address + size
    if 0x20000000 <= address and end <= 0x40000000:
        return "SRAM"
    if 0x08000000 <= address and end <= 0x10000000:
        return "Flash STM32"
    return "Другая"


def allocations(path):
    if not path:
        return []
    with open(path, "rb") as stream:
        elf = ELFFile(stream)
        if elf.elfclass != 32 or not elf.little_endian:
            raise ValueError("Ожидается 32-битный ELF little-endian")
        rows = []
        for section in elf.iter_sections():
            flags = section["sh_flags"]
            start, size = section["sh_addr"], section["sh_size"]
            if not (flags & 2) or not size:
                continue
            rows.append(
                {
                    "name": section.name,
                    "region": region(start, size),
                    "start": start,
                    "end": start + size - 1,
                    "size": size,
                    "access": "R"
                    + ("W" if flags & 1 else "")
                    + ("X" if flags & 4 else ""),
                }
            )
        return sorted(rows, key=lambda r: r["start"])


def guard_rule(point, text, mode):
    """Thresholds use the integer's decoded type, including signed bitfields."""
    try:
        n = int(text.strip(), 0)
    except ValueError:
        raise ValueError("Введите целое число, например 256 или 0xA55A.") from None
    bits = point.bits or point.size * 8
    signed = point.fmt == "signed" if point.bits else point.fmt.islower()
    if not (-(1 << (bits - 1)) if signed else 0) <= n < 1 << (bits - int(signed)):
        raise ValueError(f"Число выходит за диапазон поля ({bits} бит).")
    if mode == "guard":
        return {"low": n, "high": n}
    if n < 0:
        raise ValueError("Размер памяти должен быть неотрицательным.")
    return {"low": n} if mode == "free" else {"high": n}


def statistics(frames, key, rule):
    low, high = rule.get("low"), rule.get("high")
    data = []
    for _, values in reversed(frames):
        if not values:
            break
        if key in values:
            data.append(values[key])
    if not data:
        return {}
    failed = [
        v
        for v in data
        if (low is not None and v < low) or (high is not None and v > high)
    ]
    return {
        "last": data[0],
        "minimum": min(data),
        "maximum": max(data),
        "samples": len(data),
        "failed": len(failed),
        "last_failure": failed[0] if failed else None,
    }


class MemoryDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.owner = parent
        self.setWindowTitle("Карта памяти и контроль RAM")
        self.resize(895, 640)
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Секция AXF", "Область", "Начало", "Конец", "Байт", "Доступ"]
        )
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().hide()
        self.table.setColumnWidth(0, 220)
        self.table.setColumnWidth(1, 135)
        self.table.setColumnWidth(2, 120)
        self.table.setColumnWidth(3, 120)
        layout.addWidget(self.table)
        hint = QLabel(
            "Добавьте целочисленную переменную в наблюдение. Выберите метку RAM или показатель свободного стека / кучи из прошивки. Единицы задаёт прошивка."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        controls = QHBoxLayout()
        self.select = QComboBox()
        self.select.setMinimumContentsLength(18)
        self.select.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.mode = QComboBox()
        for title, mode in [
            ("Метка • равно", "guard"),
            ("Свободно • минимум", "free"),
            ("Занято • максимум", "used"),
        ]:
            self.mode.addItem(title, mode)
        self.limit = QLineEdit()
        self.limit.setPlaceholderText("0xA55A или 256")
        self.apply = QPushButton("В анализ…")
        self.apply.clicked.connect(self.save_rule)
        for obj in [self.select, self.mode, self.limit, self.apply]:
            controls.addWidget(obj)
        layout.addLayout(controls)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setMinimumHeight(60)
        layout.addWidget(self.result)
        footer = QHBoxLayout()
        footer.addWidget(
            QLabel("Окно наблюдения • до 10 000 последних выборок после разрыва связи")
        )
        footer.addStretch()
        export = QPushButton("Сохранить JSON")
        export.clicked.connect(self.export)
        footer.addWidget(export)
        layout.addLayout(footer)
        self.signature = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        self.refresh()

    def load_map(self, path):
        self.rows = []
        try:
            self.rows = allocations(path)
        except Exception as e:  # noqa: BLE001
            self.summary.setText(f"Ошибка чтения AXF • {e}")
        else:
            ram = sum(r["size"] for r in self.rows if r["region"] == "SRAM")
            flash = sum(r["size"] for r in self.rows if r["region"] == "Flash STM32")
            self.summary.setText(
                f"Секции по адресам выполнения • SRAM {ram:,} Б • Flash STM32 {flash:,} Б. Классификация по типовым адресам."
                if self.rows
                else "Откройте AXF для карты памяти. Контроль переменных доступен и в деморежиме."
            )
        self.table.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            for j, text in enumerate(
                (
                    r["name"],
                    r["region"],
                    f"0x{r['start']:08X}",
                    f"0x{r['end']:08X}",
                    str(r["size"]),
                    r["access"],
                )
            ):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if j == 1:
                    item.setForeground(
                        QColor("#119b84" if r["region"] == "SRAM" else "#628cc3")
                    )
                self.table.setItem(i, j, item)

    def refresh(self):
        w = self.owner
        path = "" if w.demo.isChecked() else w.sources[0]
        if self.signature != (path, id(w.symbols)):
            self.load_map(path)
            self.signature = (path, id(w.symbols))
            self.keys = None
            self.select.clear()
            self.limit.clear()
        points = {
            k: p
            for k, p in w.watch.items()
            if not p.aggregate and p.fmt not in ("f", "d")
        }
        if self.keys != list(points):
            current = self.select.currentText()
            self.keys = list(points)
            self.select.clear()
            self.select.addItems(self.keys)
            if current in points:
                self.select.setCurrentText(current)
        key = self.select.currentText()
        self.apply.setEnabled(bool(key) and not (w.log or w.capture))
        self.detail = {}
        if not key:
            self.result.setText("Нет целочисленных переменных в наблюдении.")
            return
        try:
            rule = (
                guard_rule(points[key], self.limit.text(), self.mode.currentData())
                if self.limit.text().strip()
                else {}
            )
        except ValueError as e:
            self.result.setText(str(e))
            return
        stats = statistics(w.live.samples(), key, rule)
        self.detail = {"channel": key, "rule": rule, "stats": stats}
        if not stats:
            self.result.setText("В буфере нет значений выбранного канала.")
            return
        failure = stats["last_failure"]
        verdict = (
            (
                f"Нарушений {stats['failed']} из {stats['samples']} • последнее значение вне границ {failure}"
                if failure is not None
                else "Нарушений в окне нет"
            )
            if rule
            else "Введите порог для проверки."
        )
        self.result.setText(
            f"Последнее {stats['last']}    Мин. {stats['minimum']}    Макс. {stats['maximum']}\n{verdict}"
        )

    def save_rule(self):
        self.refresh()
        w = self.owner
        key = self.select.currentText()
        if not key or w.log or w.capture:
            return
        try:
            rule = guard_rule(w.watch[key], self.limit.text(), self.mode.currentData())
        except ValueError as e:
            QMessageBox.warning(self, "Контроль RAM", str(e))
            return
        cfg = w.config
        existing = cfg["rules"].get(key, {})
        if "when" in existing or key in getattr(w, "project_rules", {}):
            QMessageBox.warning(
                self,
                "Контроль RAM",
                "Для канала настроено условное или проектное правило. Измените его в анализе.",
            )
            return
        if (
            QMessageBox.question(
                self,
                "Контроль RAM",
                f"Заменить обе границы для {key} и включить анализ при следующей записи?\nМин. {rule.get('low', '—')}    Макс. {rule.get('high', '—')}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        if cfg is not w.config or w.log or w.capture or key not in w.watch:
            return
        cfg["enabled"] = True
        cfg["rules"][key] = {
            **{k: v for k, v in existing.items() if k not in ("low", "high")},
            **rule,
        }
        w.preferences.setValue(w.settings_key, json.dumps(cfg))
        QMessageBox.information(
            self,
            "Контроль RAM",
            "Правило сохранено. При записи следите за событиями анализа.",
        )

    def export(self):
        self.refresh()
        path, _ = QFileDialog.getSaveFileName(
            self, "Карта памяти", "memory.json", "JSON (*.json)"
        )
        if not path:
            return
        report = {
            "time": datetime.now().astimezone().isoformat(),
            "sections": self.rows,
            "watch": self.detail,
        }
        try:
            Path(path).write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as e:
            QMessageBox.warning(self, "Экспорт", str(e))
