"""Offline diagnostic report for a ProbeView Cortex-M CPU snapshot."""

import json
from pathlib import Path

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

CORES = {0xC20: "M0", 0xC60: "M0+", 0xC23: "M3", 0xC24: "M4", 0xC27: "M7"}
VECTORS = {
    0: "Обычное выполнение",
    2: "NMI",
    3: "HardFault",
    4: "MemManage",
    5: "BusFault",
    6: "UsageFault",
    11: "SVCall",
    12: "DebugMonitor",
    14: "PendSV",
    15: "SysTick",
}
STATUS = {
    "HFSR": {
        1: "VECTTBL • ошибка чтения таблицы векторов",
        30: "FORCED • другое исключение перешло в HardFault. Проверьте CFSR",
        31: "DEBUGEVT • событие отладки",
    },
    "CFSR": {
        0: "IACCVIOL • запрещено выполнение инструкции",
        1: "DACCVIOL • запрещён доступ к данным",
        3: "MUNSTKERR • нарушение защиты при восстановлении стека",
        4: "MSTKERR • нарушение защиты при сохранении стека",
        5: "MLSPERR • нарушение защиты при сохранении состояния FPU",
        8: "IBUSERR • ошибка шины при выборке инструкции",
        9: "PRECISERR • синхронная ошибка шины данных",
        10: "IMPRECISERR • асинхронная ошибка шины. Сохранённый PC может быть уже за проблемной инструкцией",
        11: "UNSTKERR • ошибка чтения стека",
        12: "STKERR • ошибка записи стека",
        13: "LSPERR • ошибка шины при сохранении состояния FPU",
        16: "UNDEFINSTR • неизвестная инструкция",
        17: "INVSTATE • недопустимое состояние процессора",
        18: "INVPC • некорректный возврат из исключения",
        19: "NOCP • недоступен сопроцессор",
        24: "UNALIGNED • невыровненный доступ",
        25: "DIVBYZERO • деление на ноль",
    },
}
EXC_RETURN = {0xFFFFFF00 | v for v in (0xF1, 0xF9, 0xFD, 0xE1, 0xE9, 0xED)}


def uint(v):
    if type(v) is not int or not 0 <= v <= 0xFFFFFFFF:
        raise ValueError("Неверное 32-битное значение в снимке")
    return v


def describe(data: dict) -> str:
    if not isinstance(data, dict):
        raise TypeError("Ожидается объект JSON")
    regs, fault = data.get("registers"), data.get("fault")
    stacks, locations = data.get("stacks", {}), data.get("locations", {})
    if not all(isinstance(d, dict) for d in (regs, fault, stacks, locations)):
        raise ValueError("Нужен снимок cpu.json с регистрами ядра")
    core = CORES.get((uint(data.get("cpuid")) >> 4) & 0xFFF)
    if core is None:
        raise ValueError("Неподдерживаемое ядро Cortex-M")

    def location(v):
        info = locations.get(f"0x{v & ~1:08x}", {})
        if not isinstance(info, dict):
            return ""
        where = info.get("file", "")
        if where and info.get("line"):
            where = f"{where}:{info['line']}"
        return "  ".join(str(x) for x in (info.get("function"), where) if x)

    def register(k, v):
        symbol = location(v) if k in ("PC", "LR") and v not in EXC_RETURN else ""
        return f"{k:<6} 0x{uint(v):08X}  {symbol}".rstrip()

    exc = uint(regs.get("xPSR", fault.get("ICSR"))) & 511
    vector = VECTORS.get(exc, f"IRQ {exc - 16}" if exc >= 16 else f"Исключение {exc}")
    lines = [
        f"Cortex-{core}   •   {vector}   •   {data.get('timestamp', '')}",
        "Состояние на момент остановки. Статусные флаги могут относиться к более ранним событиям.",
    ]
    if "ICSR" in fault and uint(fault["ICSR"]) & 511 != exc:
        lines.append("Внимание • ICSR и xPSR указывают разные исключения.")
    lines.extend(["", "Регистры при остановке"])
    for k in ("PC", "LR", "SP", "MSP", "PSP", "xPSR"):
        if k in regs:
            lines.append(register(k, uint(regs[k])))
    basic = core in ("M0", "M0+")
    if basic:
        lines.append(
            "В ARMv6-M недоступны подробные причины CFSR и HFSR. Проверьте сохранённый PC и стек."
        )
        cfsr = 0
    else:
        cfsr = uint(fault.get("CFSR", 0))
        for reg, flags in STATUS.items():
            if reg not in fault:
                continue
            bits = uint(fault[reg])
            lines.extend(["", register(reg, bits)])
            lines.extend(desc for bit, desc in flags.items() if bits & (1 << bit))
        for bit, k in ((7, "MMFAR"), (15, "BFAR")):
            if k in fault and cfsr & (1 << bit):
                lines.append(register(k, uint(fault[k])))
    if exc:
        lines.extend(["", "Возможный кадр исключения"])
        lr = regs.get("LR")
        if lr not in EXC_RETURN or (lr & 16 == 0 and core not in ("M4", "M7")):
            lines.append(
                "LR не содержит распознанный EXC_RETURN. Обработчик мог изменить LR."
            )
        elif cfsr & 0x3838:
            lines.append("Ошибка стека. Восстановление кадра ненадёжно.")
        else:
            name = "PSP" if lr & 4 else "MSP"
            words = stacks.get(name, [])
            if not isinstance(words, list) or len(words) < 8:
                lines.append(f"Для {name} не хватает восьми слов стека.")
            else:
                frame = [uint(x) for x in words[:8]]
                # Even with an FP extension, the eight core words start at SP.
                psr = frame[7]
                if (
                    not psr & (1 << 24)
                    or bool(psr & 511) == bool(lr & 8)
                    or frame[6] & 1
                ):
                    lines.append(
                        f"Вершина {name} не похожа на кадр. Возможно, указатель изменился внутри обработчика."
                    )
                else:
                    lines.append(
                        f"Стек {name}. Проверьте, что обработчик не успел изменить SP."
                    )
                    for key, v in zip(
                        ("R0", "R1", "R2", "R3", "R12", "LR", "PC", "xPSR"), frame
                    ):
                        lines.append(register(key, v))
    else:
        lines.append("Во время снимка ядро не обрабатывало исключение.")
    warnings = data.get("warnings", [])
    if warnings and isinstance(warnings, list):
        lines.extend(["", "Замечания при захвате", *map(str, warnings)])
    return "\n".join(lines) + "\n"


class FaultDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("HardFault • разбор исключений")
        self.resize(800, 560)
        self.base = Path(parent.base)
        page = QVBoxLayout(self)
        top = QHBoxLayout()
        load = QPushButton("Открыть cpu.json…")
        self.save = QPushButton("Экспорт отчёта…")
        self.save.setEnabled(False)
        top.addWidget(load)
        top.addStretch()
        top.addWidget(self.save)
        page.addLayout(top)
        page.addWidget(QLabel("Выберите снимок ядра из папки события ProbeView."))
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        page.addWidget(self.report)
        load.clicked.connect(self.open_file)
        self.save.clicked.connect(self.export)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Снимок ядра", str(self.base), "JSON (*.json)"
        )
        if not path:
            return
        try:
            with Path(path).open("rb") as f:
                raw = f.read(1048577)
            if len(raw) > 1048576:
                raise ValueError("Снимок больше 1 МиБ")
            result = describe(json.loads(raw))
        except (ValueError, TypeError, OSError, RecursionError) as e:
            QMessageBox.warning(self, "Ошибка снимка", str(e))
            return
        self.report.setPlainText(result)
        self.base = Path(path).parent
        self.save.setEnabled(True)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отчёт", str(self.base / "HardFault.txt"), "Текст (*.txt)"
        )
        if path:
            try:
                Path(path).write_text(self.report.toPlainText(), encoding="utf-8")
            except OSError as e:
                QMessageBox.warning(self, "Ошибка записи", str(e))
