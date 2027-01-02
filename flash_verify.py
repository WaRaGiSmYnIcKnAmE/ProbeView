"""Read-only comparison of file-backed STM32 Flash bytes at ELF load addresses."""

from pathlib import Path
from threading import Event

from elftools.elf.elffile import ELFFile
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QPlainTextEdit,
)

import adapters
import recovery
from probe import Probe, PROFILES

BASE = 0x08000000
MAX_KIB = 4096


def image(path, kib):
    if not 1 <= kib <= MAX_KIB:
        raise ValueError("Проверьте размер Flash")
    end = BASE + kib * 1024
    spans = []
    skipped = 0
    with Path(path).open("rb") as stream:
        elf = ELFFile(stream)
        if (
            elf.elfclass != 32
            or not elf.little_endian
            or elf["e_machine"] != "EM_ARM"
            or elf["e_type"] != "ET_EXEC"
            or elf.num_segments() > 1024
        ):
            raise ValueError("Нужен исполняемый AXF / ELF для ARM Cortex-M")
        for seg in elf.iter_segments():
            if seg["p_type"] != "PT_LOAD" or not seg["p_filesz"]:
                continue
            start, size = seg["p_paddr"], seg["p_filesz"]
            if start >= BASE + MAX_KIB * 1024 or start + size <= BASE:
                skipped += 1
                continue
            if start < BASE or start + size > end or size > seg["p_memsz"]:
                raise ValueError(
                    f"Сегмент 0x{start:08X} выходит за границы. Проверьте AXF и объём Flash."
                )
            spans.append((start, size, seg["p_offset"]))
        if not spans:
            raise ValueError("Нет загружаемых сегментов Flash STM32 в AXF")
        last = BASE
        regions = []
        for start, size, offset in sorted(spans):
            if start < last:
                raise ValueError("Сегменты Flash перекрываются")
            stream.seek(offset)
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("Сегмент AXF неполный")
            regions.append((start, data))
            last = start + size
    return regions, skipped


def compare(device, path, kib, stop, progress):
    regions, skipped = image(path, kib)
    total = sum(len(data) for _, data in regions)
    examples = []
    checked = differences = 0
    if stop.is_set():
        return "Проверка отменена"
    try:
        device.open(False)
        for start, data in regions:
            offset = 0
            while offset < len(data):
                if stop.is_set():
                    return f"Проверка отменена • прочитано {checked} из {total} Б"
                addr = start + offset
                n = min(len(data) - offset, 256 - addr % 256)
                actual = device.read(addr, n)
                if len(actual) != n:
                    raise IOError(f"Неполное чтение с 0x{addr:08X}")
                expected = data[offset : offset + n]
                if expected != actual:
                    for idx, (a, b) in enumerate(zip(expected, actual)):
                        if a != b:
                            differences += 1
                            if len(examples) < 16:
                                examples.append(
                                    f"0x{addr + idx:08X}    {a:02X}    {b:02X}"
                                )
                offset += n
                checked += n
                progress[0] = f"Прочитано {checked} из {total} Б"
    finally:
        device.close()
    report = [
        f"Отличаются {differences} Б" if differences else "Проверенные байты совпадают",
        f"Сверено {checked} Б • сегментов Flash {len(regions)}",
    ]
    if skipped:
        report.append(
            f"Вне области проверки ещё {skipped} сегм. PT_LOAD. Сравнение частичное."
        )
    if examples:
        report.extend(["Первые различия", "Адрес         AXF   МК", *examples])
    report.append("Проверенные диапазоны")
    report.extend(f"0x{a:08X} — 0x{a + len(b) - 1:08X}" for a, b in regions)
    return "\n".join(report)


class VerifyDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle("Сверить Flash с AXF")
        self.resize(580, 420)
        box = QVBoxLayout(self)
        box.addWidget(
            QLabel(
                "Укажите фактический объём Flash с адреса 0x08000000.\nДля STM32L051C8 это 64 КиБ. Чтение по SWD может влиять на сон."
            )
        )
        self.capacity = QSpinBox()
        self.capacity.setRange(1, MAX_KIB)
        self.capacity.setSuffix(" КиБ")
        self.capacity.setValue(64)
        box.addWidget(self.capacity)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        box.addWidget(self.report)
        self.start = QPushButton("Сверить без сброса")
        self.start.clicked.connect(self.begin)
        box.addWidget(self.start)
        self.cancel = QPushButton("Закрыть")
        self.cancel.clicked.connect(self.reject)
        box.addWidget(self.cancel)
        self.task = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        reason = self.reason()
        self.report.setPlainText(
            reason
            or f"{parent.sources[0]}\n{parent.adapter.currentText()}\nПроверяем только байты из загружаемых сегментов Flash. Плата продолжает работать."
        )
        self.start.setEnabled(not reason)

    def reason(self):
        p = self.parent()
        if p.device or p.pending or p.log or p.capture or recovery.find(p.preferences):
            return "Завершите запись и отключите соединение в ProbeView."
        if p.demo.isChecked() or not p.sources[0]:
            return "Выключите деморежим и загрузите AXF / ELF платы."
        return ""

    def begin(self):
        p = self.parent()
        reason = self.reason()
        if reason:
            self.report.setPlainText(reason)
            return
        key = p.adapter.currentData()
        self.stop = Event()
        self.progress = ["Подключение без сброса…"]
        try:
            dev = Probe(key) if key in PROFILES else adapters.create(key)
            self.task = p.executor.submit(
                compare,
                dev,
                p.sources[0],
                self.capacity.value(),
                self.stop,
                self.progress,
            )
        except Exception as e:
            self.report.setPlainText(str(e))
            return
        self.capacity.setEnabled(False)
        self.start.setEnabled(False)
        self.cancel.setText("Отменить")
        self.timer.start(150)
        self.poll()

    def poll(self):
        if not self.task.done():
            self.report.setPlainText(self.progress[0])
            return
        self.timer.stop()
        try:
            self.report.setPlainText(self.task.result())
        except Exception as e:
            self.report.setPlainText(f"Сверка не завершена • {e}")
        self.task = None
        self.capacity.setEnabled(True)
        self.start.setEnabled(True)
        self.cancel.setText("Закрыть")

    def reject(self):
        if self.task:
            self.stop.set()
            return
        super().reject()
