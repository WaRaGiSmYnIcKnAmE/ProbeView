import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCompleter,
    QFileDialog,
    QListWidgetItem,
    QTableWidgetItem,
)

from probe import Probe, PROFILES
from capture import Capture
from firmware_ui import FirmwareDialog
from PySide6.QtWidgets import QMessageBox
from recorder import Recorder
from symbols import Point, load_symbols, load_svd
from ui import Window


class Demo:
    def open(self, reset):
        self.start = time.monotonic() if reset else 0

    def close(self):
        pass

    def read(self, address, size):
        tick = int((time.monotonic() - self.start) * 10)
        if address == 0x20000004:
            return struct.pack("<f", 24 + tick % 50 / 10)
        return struct.pack("<I", (tick + address % 97) % 65536)


def sample(device, plan, stop):
    rows = []
    for group, name, point in plan:
        if stop.is_set():
            break
        stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        data = device.read(point.address, point.size)
        value = struct.unpack("<" + point.fmt, data)[0]
        rows.append(
            (
                group,
                stamp,
                name,
                f"0x{point.address:08X}",
                format(value, ".7g") if point.fmt == "f" else str(value),
                "0x" + data[::-1].hex().upper(),
            )
        )
    return rows


class Monitor(Window):
    def __init__(self):
        super().__init__()
        for key, label in PROFILES.items():
            self.adapter.addItem(label, key)
        self.adapter.setCurrentIndex(
            max(0, self.adapter.findData(self.preferences.value("adapter", "auto")))
        )
        self.adapter.currentIndexChanged.connect(
            lambda: self.preferences.setValue("adapter", self.adapter.currentData())
        )
        self.adapter.setToolTip(
            "Mini • V2-совместимый USB-стик, прошивка от V2J24. Сначала максимальная частота, затем ниже при ошибках связи."
        )
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.pending = self.device = self.log = None
        self.stop = Event()
        self.capture = None
        self.track_btn.clicked.connect(self.track)
        self.hardware.toggled.connect(
            lambda on: self.track_status.setText(
                "Остановка и автопродолжение" if on else "Опрос без остановки ядра"
            )
        )
        self.base = Path.home() / "ProbeView"
        self.folder_label.setText(str(self.base))
        self.symbols, self.blocks, self.watch = {}, {}, {}
        self.firmware_btn.clicked.connect(self.firmware)
        self.connect_btn.clicked.connect(self.toggle)
        self.log_btn.clicked.connect(self.record)
        self.folder_btn.clicked.connect(self.folder)
        self.axf_btn.clicked.connect(lambda: self.load(True))
        self.svd_btn.clicked.connect(lambda: self.load(False))
        self.demo.toggled.connect(self.mode)
        self.add_btn.clicked.connect(self.add)
        self.name.returnPressed.connect(self.add)
        self.remove_btn.clicked.connect(self.remove)
        self.peripherals.itemChanged.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(20)
        self.next_read = 0
        self.mode(self.demo.isChecked())

    def firmware(self):
        dialog = FirmwareDialog(self, self.adapter.currentData(), self.executor)
        dialog.exec()
        dialog.deleteLater()

    def mode(self, demo):
        self.hardware.setChecked(False)
        if demo:
            self.real = self.symbols, self.blocks, self.watch, self.selected()
            self.symbols = {
                n: Point(0x20000000 + i * 4, 4, f)
                for i, (n, f) in enumerate(
                    [("counter", "I"), ("temperature", "f"), ("speed", "I")]
                )
            }
            self.watch = dict(self.symbols)
            self.blocks = {
                "GPIOA": {
                    "IDR": Point(0x40020010, 4, "I"),
                    "ODR": Point(0x40020014, 4, "I"),
                },
                "TIM2": {"CNT": Point(0x40000024, 4, "I")},
            }
            checked = ["GPIOA"]
        elif hasattr(self, "real"):
            self.symbols, self.blocks, self.watch, checked = self.real
        else:
            checked = []
        self.populate(checked)

    def selected(self):
        return [
            item.text()
            for i in range(self.peripherals.count())
            if (item := self.peripherals.item(i)).checkState() == Qt.Checked
        ]

    def populate(self, checked):
        self.name.clear()
        self.name.setCompleter(QCompleter(sorted(self.symbols), self.name))
        self.peripherals.clear()
        for key in sorted(self.blocks):
            item = QListWidgetItem(key)
            item.setCheckState(Qt.Checked if key in checked else Qt.Unchecked)
            self.peripherals.addItem(item)
        self.refresh()

    def load(self, axf):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть",
            "",
            "Keil (*.axf *.elf *.AXF *.ELF)" if axf else "CMSIS (*.svd *.SVD *.xml)",
        )
        if not path:
            return
        try:
            values = (load_symbols if axf else load_svd)(path)
            if not values:
                raise ValueError("Нет доступных данных")
        except Exception as e:
            self.status.setText(str(e))
            return
        if axf:
            self.symbols = values
            self.watch = {k: values[k] for k in self.watch if k in values}
            self.axf_label.setText(Path(path).name)
            self.populate(self.selected())
        else:
            self.blocks = values
            self.svd_label.setText(Path(path).name)
            self.populate([])
        self.status.setText(f"Загружено объектов • {len(values)}")

    def add(self):
        key = self.name.text().strip()
        if key not in self.symbols:
            self.status.setText(
                "Имя не найдено • Проверьте AXF и отладочную информацию"
            )
            return
        self.watch[key] = self.symbols[key]
        self.name.clear()
        self.refresh()

    def remove(self):
        for row in self.variables.selectionModel().selectedRows():
            self.watch.pop(self.variables.item(row.row(), 0).text(), None)
        self.refresh()

    def refresh(self):
        self.plan = [("", n, p) for n, p in self.watch.items()]
        self.plan.extend(
            (g, n, p) for g in self.selected() for n, p in self.blocks[g].items()
        )
        self.variables.setRowCount(len(self.watch))
        self.registers.setRowCount(len(self.plan) - len(self.watch))
        for i, (g, n, p) in enumerate(self.plan):
            table, row = (
                (self.registers, i - len(self.watch)) if g else (self.variables, i)
            )
            for col, s in enumerate(
                [f"{g}.{n}" if g else n, f"0x{p.address:08X}", "—", "—"]
            ):
                table.setItem(row, col, QTableWidgetItem(s))
        self.controls()

    def controls(self):
        online = self.device is not None
        busy = self.pending is not None and self.operation != "read"
        self.track_btn.setEnabled(
            bool(self.capture)
            or (online and not busy and not self.log and bool(self.watch))
        )
        self.hardware.setEnabled(not self.capture and not self.demo.isChecked())
        self.interval.setEnabled(not self.capture)
        self.connect_btn.setEnabled(not busy)
        self.connect_btn.setText("Отключить" if online else "Подключить")
        self.firmware_btn.setEnabled(not online and not self.demo.isChecked())
        self.adapter.setEnabled(not online and not self.demo.isChecked())
        self.demo.setEnabled(not online)
        self.reset.setEnabled(not online and not self.demo.isChecked())
        self.log_btn.setEnabled(online and not busy and bool(self.plan))
        self.log_btn.setText("Остановить" if self.log else "Начать запись")
        for w in [
            self.folder_btn,
            self.name,
            self.add_btn,
            self.remove_btn,
            self.peripherals,
        ]:
            w.setEnabled(not self.log and not self.capture)
        for w in [self.axf_btn, self.svd_btn]:
            w.setEnabled(
                not self.log and not self.capture and not self.demo.isChecked()
            )

    def folder(self):
        path = QFileDialog.getExistingDirectory(self, "Папка журналов", str(self.base))
        if path:
            self.base = Path(path)
            self.folder_label.setText(path)

    def finish_log(self):
        log, self.log = self.log, None
        if log:
            log.close()

    def record(self):
        try:
            if self.log:
                path = self.log.path
                self.finish_log()
                self.status.setText(f"Сохранено • {path}")
            else:
                self.log = Recorder(
                    self.base, ["", *self.selected()], self.demo.isChecked()
                )
                self.status.setText(f"Запись • {self.log.path}")
                self.next_read = 0
        except OSError as e:
            self.status.setText(str(e))
        self.controls()

    def toggle(self):
        if self.device:
            self.disconnect_device("Отключено")
            return
        self.stop.clear()
        self.device = (
            Demo() if self.demo.isChecked() else Probe(self.adapter.currentData())
        )
        self.operation = "open"
        self.pending = self.executor.submit(self.device.open, self.reset.isChecked())
        self.status.setText("Подключение…")
        self.controls()

    def disconnect_device(self, message):
        self.stop.set()
        try:
            self.finish_log()
        except OSError as e:
            message += f" • {e}"
        self.operation = "close"
        self.pending = self.executor.submit(self.device.close)
        self.status.setText(message)
        self.refresh()

    def track(self):
        if self.capture:
            self.stop.set()
            self.track_btn.setEnabled(False)
            return
        i = self.variables.currentRow()
        if i < 0:
            self.status.setText("Выберите строку переменной")
            return
        name = self.variables.item(i, 0).text()
        hardware = self.hardware.isChecked()
        if (
            hardware
            and QMessageBox.warning(
                self,
                "Точка наблюдения DWT",
                "Каждая запись ядра кратко остановит программу. Это меняет тайминги и может вызвать сброс watchdog. При потере связи ядро может остаться остановленным. Продолжить?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        if not self.device or self.operation == "close" or name not in self.watch:
            return
        self.capture = Capture(name, self.watch[name], hardware)
        self.track_row = i
        self.track_btn.setText("Завершить")
        self.operation = "track"
        # Replace an in-flight sample only after checking its result on the same worker.
        prior = self.pending
        capture, device, base, demo = (
            self.capture,
            self.device,
            self.base,
            self.demo.isChecked(),
        )

        def acquire():
            if prior:
                prior.result()
            if not self.stop.is_set():
                capture.run(device, self.stop, base, demo)

        self.pending = self.executor.submit(acquire)
        self.refresh()
        self.variables.selectRow(i)

    def update_track(self):
        c = self.capture
        self.track_status.setText(f"{c.name} • {c.count} записей")
        self.status.setText(f"{c.message} • {c.path or ''}")
        if c.latest:
            for col in (2, 3):
                self.variables.item(self.track_row, col).setText(c.latest[col + 2])

    def poll(self):
        if self.capture:
            self.update_track()
            if not self.pending.done():
                return
            c, self.capture = self.capture, None
            self.track_btn.setText("Следить за выбранной")
            error = self.pending.exception()
            self.pending = None
            if error:
                message = f"Ошибка • {error}"
                if c.hardware:
                    message += " • Проверьте состояние ядра и DWT"
            else:
                message = f"Записей {c.count} • {c.path}"
            self.disconnect_device(message)
            return
        if self.pending:
            if not self.pending.done():
                return
            future, self.pending = self.pending, None
            if self.operation == "close":
                self.device = None
            try:
                rows = future.result()
                if self.operation == "open":
                    self.status.setText(
                        "Демо • Подключено"
                        if self.demo.isChecked()
                        else f"ST-Link {self.device.version} • SWD {self.device.hz / 1e6:g} МГц"
                    )
                    self.next_read = 0
                elif self.operation == "read" and self.snapshot is self.plan:
                    for i, (g, _, _, _, value, raw) in enumerate(rows):
                        table, row = (
                            (self.registers, i - len(self.watch))
                            if g
                            else (self.variables, i)
                        )
                        table.item(row, 2).setText(value)
                        table.item(row, 3).setText(raw)
                    if self.log and self.log is self.recording:
                        self.log.write(rows)
            except Exception as e:
                if self.device:
                    self.disconnect_device(str(e))
                else:
                    self.status.setText(str(e))
                self.controls()
                return
            if self.operation != "read":
                self.controls()
        if self.device and self.plan and time.monotonic() >= self.next_read:
            self.next_read = time.monotonic() + self.interval.value() / 1000
            self.snapshot, self.recording = self.plan, self.log
            self.operation = "read"
            self.pending = self.executor.submit(
                sample, self.device, self.plan, self.stop
            )

    def closeEvent(self, event):
        self.timer.stop()
        self.stop.set()
        if self.device and self.operation != "close":
            self.executor.submit(self.device.close)
        self.executor.shutdown()
        try:
            self.finish_log()
        finally:
            super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = Monitor()
    if "--self-test" in sys.argv:
        import libusb_package
        from pyocd.probe.stlink.stlink import STLink
        from pyocd.probe.stlink.usb import STLinkUSBInterface

        if libusb_package.get_libusb1_backend() is None:
            sys.exit(2)
        window.demo.setChecked(True)
        window.close()
        sys.exit(0)
    window.show()
    sys.exit(app.exec())
