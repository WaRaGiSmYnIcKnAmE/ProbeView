import json
import hashlib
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
import adapters
from sessions import Live
from triggers import TriggerDialog, Trigger
from analysis_engine import channel
import event_count
from diagnostics import SnapshotTask
from PySide6.QtWidgets import QMenu, QPushButton
from capture import Capture
from trace_ring import TraceRing
from keil_ui import open_project
from analysis_ui import AnalysisDialog
from firmware_ui import FirmwareDialog
from PySide6.QtWidgets import QMessageBox
from recorder import Recorder
import disk_guard
from symbols import descendants, read_point, Point, load_symbols, load_svd
from ui import Window


class Demo:
    def open(self, reset):
        self.start = time.monotonic() if reset else 0

    def close(self):
        pass

    def read(self, address, size):
        tick = int((time.monotonic() - self.start) * 10)
        if 0x20000010 <= address < 0x20000018:
            data = struct.pack("<If", tick % 65536, 24 + tick % 50 / 10)
            start = address - 0x20000010
            return data[start : start + size]
        if address == 0x20000004:
            return struct.pack("<f", 24 + tick % 50 / 10)
        return struct.pack("<I", (tick + address % 97) % 65536)


def sample(device, plan, stop, check_fault=False):
    rows = []
    parent = None
    for group, name, point in plan:
        if stop.is_set():
            break
        if not group and parent and name.startswith(parent + "."):
            delta = point.address - start
            data = blob[delta : delta + point.size]
        else:
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            data = read_point(device, point)
            parent = None
            if point.aggregate:
                parent, start, blob = name, point.address, data
        rows.append(point.row(name, data, stamp, group))
    if check_fault and not stop.is_set():
        return rows, int.from_bytes(device.read(0xE000ED04, 4), "little") & 511 == 3
    return rows


def reconnect(device, stop):
    while not stop.is_set():
        try:
            device.close()
        except Exception:
            pass
        if stop.wait(0.25):
            return
        try:
            device.open(False)
            return
        except Exception:
            continue


class Monitor(Window):
    def __init__(self, preferences=None):
        super().__init__(preferences)
        self.diagnostic = SnapshotTask()
        self.trigger_config = {}
        self.fault_active = False
        self.live = Live()
        self.dialogs = {}
        self.make_tools()
        for key, label in {**PROFILES, **adapters.PROFILES}.items():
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
        self.config = dict(enabled=True, learn=24, rules={})
        self.sources = ["", ""]
        self.project_rules = {}
        self.keil_btn.clicked.connect(lambda: open_project(self))
        self.ring.toggled.connect(self.select_ring)
        self.analysis = None
        self.analysis_btn.clicked.connect(self.show_analysis)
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
        self.name.textChanged.connect(self.update_commands)
        self.variables.itemSelectionChanged.connect(self.update_commands)
        self.remove_btn.clicked.connect(self.remove)
        self.variables.cellClicked.connect(self.fold)
        self.collapsed = set()
        self.name.setPlaceholderText("Имя переменной, структуры или поля")
        self.peripherals.itemChanged.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(20)
        self.next_read = 0
        self.mode(self.demo.isChecked())
        self.adapter.currentIndexChanged.connect(self.sync_adapter)
        self.sync_adapter()

    def select_ring(self, checked):
        if checked:
            self.hardware.setChecked(False)
        self.hardware.setEnabled(
            not checked
            and not self.capture
            and not self.demo.isChecked()
            and self.adapter.currentData() != "openocd"
        )
        self.track_status.setText("PV_TRACE" if checked else "Опрос без остановки ядра")

    def session_config(self):
        cfg = dict(self.config, trigger=dict(self.trigger_config))
        cfg["coverage"] = dict(self.coverage_config)
        cfg[disk_guard.KEY] = disk_guard.reserve_mib(
            self.preferences.value(disk_guard.KEY)
        )
        cfg["rules"] = dict(self.config["rules"])
        if not self.demo.isChecked() and len(self.sources) > 2:
            cfg["keil"] = self.sources[2:]
            for key, rule in self.project_rules.items():
                cfg["rules"][key] = {**rule, **cfg["rules"].get(key, {})}
        return cfg

    def read_config(self):
        scope = "demo" if self.demo.isChecked() else json.dumps(self.sources)
        self.settings_key = "analysis/" + hashlib.sha256(scope.encode()).hexdigest()
        self.config = json.loads(
            self.preferences.value(
                self.settings_key, '{"enabled":true,"learn":24,"rules":{}}'
            )
        )

    def sync_adapter(self):
        if self.adapter.currentData() == "openocd":
            self.hardware.setChecked(False)
            self.reset.setChecked(False)
        self.controls()

    def make_tools(self):
        from scope import ScopeDialog
        from telemetry import TelemetryDialog
        from replay import ReplayDialog
        from timeline import TimelineDialog
        from sleep_report import SleepDialog
        from memory_view import MemoryDialog
        from flash_verify import VerifyDialog
        from compare_sessions import CompareDialog
        from fault import FaultDialog
        from cause import CauseDialog
        from insights import InsightsDialog
        from generator import GeneratorDialog

        tools = QMenu(self)
        import profiles

        profiles.install(self, tools)
        self.night_action = tools.addAction("Ночное дежурство")
        self.night_action.triggered.connect(self.start_night)
        self.night_btn.clicked.connect(self.start_night)
        tools.addSeparator()
        self.tools_btn = QPushButton("Инструменты")
        self.tools_btn.setMenu(tools)
        self.topbar.insertWidget(self.topbar.indexOf(self.theme), self.tools_btn)
        self.tool_actions = {}

        def add(title, cls):
            action = tools.addAction(title)
            self.tool_actions[title] = action
            action.triggered.connect(lambda: self.show_tool(cls))
            return action

        add("Осциллограф", ScopeDialog)
        self.coverage_action = tools.addAction("Контроль пропусков…")
        self.coverage_action.triggered.connect(lambda: event_count.configure(self))
        self.trigger_action = tools.addAction("Условный триггер…")
        self.trigger_action.triggered.connect(self.edit_trigger)
        self.cpu_action = tools.addAction("Снимок ядра при аномалии")
        self.cpu_action.setCheckable(True)
        tools.addAction("Резерв места на диске…").triggered.connect(
            lambda: disk_guard.configure(self)
        )
        self.cpu_action.triggered.connect(self.enable_cpu)
        tools.addSeparator()
        add("Воспроизведение сеанса", ReplayDialog)
        add("Интерактивная шкала", TimelineDialog)
        add("Сон и пробуждения", SleepDialog)
        add("Карта памяти и контроль RAM", MemoryDialog)
        add("Сверить Flash с AXF…", VerifyDialog)
        add("Сравнение сеансов", CompareDialog)
        add("Разбор HardFault", FaultDialog)
        add("Причины аномалий", CauseDialog)
        add("Разбор сеанса", InsightsDialog)
        tools.addSeparator()
        add("Генератор кода Keil", GeneratorDialog)
        add("Телеметрия UART / USB CDC", TelemetryDialog)
        self.resume_btn = QPushButton("Продолжить МК")
        self.resume_btn.clicked.connect(self.diagnostic.release.set)
        self.topbar.insertWidget(self.topbar.indexOf(self.tools_btn), self.resume_btn)
        self.resume_btn.hide()
        from release_check import ReleaseCheck

        tools.addSeparator()
        self.release_check = ReleaseCheck(tools, self.preferences, self.tools_btn)
        from handbook import open_guide

        help_action = tools.addAction("Руководство ProbeView")
        help_action.setShortcut("F1")
        self.addAction(help_action)
        help_action.triggered.connect(lambda: open_guide(self))

    def rejoin_night(self):
        from recovery import find
        from night_ui import Duty

        active = find(self.preferences)
        if active is None:
            return False
        self.duty = Duty(self, active)
        self.duty.setAttribute(Qt.WA_DeleteOnClose)
        self.duty.show()
        return True

    def start_night(self):
        from night_ui import Duty

        if self.device or self.pending or not self.plan:
            self.status.setText(self.night_btn.toolTip())
            return
        if not self.verify_trigger(
            (channel(g, n) for g, n, p in self.plan if not p.aggregate), single=True
        ):
            return
        from recovery import start_lock

        try:
            lock = start_lock()
            try:
                if self.rejoin_night():
                    return
                self.duty = Duty(self)
            finally:
                lock.unlock()
            self.duty.setAttribute(Qt.WA_DeleteOnClose)
            self.duty.show()
        except Exception as error:
            self.status.setText(f"Ночное дежурство • {error}")

    def edit_trigger(self):
        d = TriggerDialog(self)
        d.exec()
        d.deleteLater()

    def enable_cpu(self, on):
        if (
            on
            and QMessageBox.warning(
                self,
                "Чёрный ящик",
                "Во время обычной записи ProbeView опрашивает ICSR и при аномалии кратко останавливает ядро для чтения регистров и стека. Это меняет тайминги и может вызвать сброс watchdog. Включить?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            self.cpu_action.setChecked(False)

    def verify_trigger(self, keys, single=False):
        if not self.trigger_config:
            return True
        missing = Trigger(self.trigger_config).names - set(keys)
        if missing or not self.config["enabled"]:
            self.status.setText(
                "Для триггера включите анализ и добавьте все каналы • "
                + ", ".join(sorted(missing))
            )
            return False
        if self.trigger_config.get("halt"):
            if (
                single
                or self.demo.isChecked()
                or self.adapter.currentData() == "openocd"
            ):
                self.status.setText(
                    "Отключите остановку в настройках триггера для этого режима"
                )
                return False
            return (
                QMessageBox.warning(
                    self,
                    "Остановка ядра",
                    "При выполнении условия программа остановит МК до нажатия «Продолжить МК». Возможен сброс watchdog. Разрешить?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                == QMessageBox.Yes
            )
        return True

    def show_tool(self, cls):
        dialog = self.dialogs.get(cls)
        if dialog is None:
            try:
                dialog = cls(self)
            except Exception as e:
                QMessageBox.warning(self, "Инструменты", str(e))
                return
            self.dialogs[cls] = dialog
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.destroyed.connect(lambda *_: self.dialogs.pop(cls, None))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def show_analysis(self):
        dialog = AnalysisDialog(self)
        if dialog.exec():
            self.preferences.setValue(self.settings_key, json.dumps(self.config))
        dialog.deleteLater()

    def firmware(self):
        if self.rejoin_night():
            return
        dialog = FirmwareDialog(self, self.adapter.currentData(), self.executor)
        dialog.exec()
        dialog.deleteLater()

    def mode(self, demo):
        self.coverage_config = {}
        self.trigger_config = {}
        self.demo_badge.setVisible(demo)
        self.status.setText("Нет подключения")
        self.read_config()
        self.ring.setChecked(False)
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
            self.symbols.update(
                {
                    "sensor": Point(0x20000010, 8, "struct"),
                    "sensor.count": Point(0x20000010, 4, "I"),
                    "sensor.data": Point(0x20000014, 4, "union"),
                    "sensor.data.temp": Point(0x20000014, 4, "f"),
                    "sensor.data.bits": Point(0x20000014, 4, "I"),
                }
            )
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
        self.variables.hint = (
            "Введите имя переменной и нажмите «Добавить»"
            if self.symbols
            else "Откройте проект Keil или файл AXF / ELF слева.\nБез платы можно включить демонстрационный режим."
        )
        self.registers.hint = (
            "Отметьте периферию в списке слева"
            if self.blocks
            else "Загрузите файл SVD для своего МК, чтобы выбрать периферию."
        )
        self.search.clear()
        self.search.setEnabled(bool(self.blocks))
        self.search.setPlaceholderText(
            "Поиск по названию" if self.blocks else "Сначала загрузите SVD"
        )
        self.name.clear()
        self.name.setPlaceholderText(
            "Имя переменной, структуры или поля"
            if self.symbols
            else "Сначала откройте проект Keil или AXF / ELF"
        )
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
            self.project_rules = {}
            self.sources = self.sources[:2]
            self.ring.setChecked(False)
        self.sources[0 if axf else 1] = path
        self.read_config()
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
        if self.symbols[key].aggregate:
            fields = descendants(self.symbols, key)
            for name in (key, *fields):
                self.watch.pop(name, None)
            self.watch[key] = self.symbols[key]
            self.watch.update(fields)
            self.collapsed.difference_update((key, *fields))
        else:
            self.watch[key] = self.symbols[key]
        self.watch = {n: self.watch[n] for n in self.symbols if n in self.watch}
        self.name.clear()
        self.refresh()

    def remove(self):
        for row in self.variables.selectionModel().selectedRows():
            key = self.variables.item(row.row(), 0).data(Qt.UserRole)
            for name in (key, *descendants(self.watch, key)):
                self.watch.pop(name, None)
        self.refresh()

    def fold(self, row, col):
        key = self.variables.item(row, 0).data(Qt.UserRole)
        if col or not self.watch[key].aggregate:
            return
        self.collapsed.symmetric_difference_update([key])
        self.render_tree()

    def render_tree(self):
        self.collapsed.intersection_update(self.watch)
        for row, (name, point) in enumerate(self.watch.items()):
            parts = name.split(".")
            parents = [
                ".".join(parts[:i])
                for i in range(1, len(parts))
                if ".".join(parts[:i]) in self.watch
            ]
            self.variables.setRowHidden(row, any(p in self.collapsed for p in parents))
            prefix = "  " * len(parents)
            if point.aggregate:
                prefix += "▸ " if name in self.collapsed else "▾ "
            item = self.variables.item(row, 0)
            item.setData(Qt.UserRole, name)
            item.setText(prefix + (name[len(parents[-1]) + 1 :] if parents else name))
            item.setToolTip(name)

    def refresh(self):
        if self.coverage_config:
            try:
                event_count.validate(self.coverage_config, self.watch)
            except ValueError:
                self.coverage_config = {}
        self.variables.flashes.clear()
        self.registers.flashes.clear()
        self.indices = {n: i for i, n in enumerate(self.watch)}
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
        self.render_tree()
        self.controls()

    def update_commands(self):
        editable = not self.log and not self.capture
        self.name.setEnabled(editable and bool(self.symbols))
        self.add_btn.setEnabled(
            self.name.isEnabled() and bool(self.name.text().strip())
        )
        self.remove_btn.setEnabled(editable and bool(self.variables.selectedItems()))

    def controls(self):
        online = self.device is not None
        busy = self.pending is not None and self.operation != "read"
        self.track_btn.setEnabled(
            bool(self.capture)
            or (online and not busy and not self.log and bool(self.watch))
        )
        self.ring.setEnabled(not self.capture and not self.demo.isChecked())
        self.hardware.setEnabled(
            not self.capture
            and not self.demo.isChecked()
            and not self.ring.isChecked()
            and self.adapter.currentData() != "openocd"
        )
        self.coverage_action.setEnabled(not self.log and not self.capture and not busy)
        key = self.coverage_config.get("name")
        self.coverage_action.setText(
            f"Контроль пропусков • {key}…" if key else "Контроль пропусков…"
        )
        self.trigger_action.setEnabled(not self.log and not self.capture and not busy)
        cpu_ok = not self.demo.isChecked() and self.adapter.currentData() != "openocd"
        self.cpu_action.setEnabled(
            cpu_ok and not self.log and not self.capture and not busy
        )
        if not cpu_ok:
            self.cpu_action.setChecked(False)
        self.keil_btn.setEnabled(not online and not self.demo.isChecked())
        self.interval.setEnabled(not self.capture)
        recovering = self.pending is not None and self.operation == "recover"
        self.connect_btn.setEnabled(not busy or recovering)
        self.connect_btn.setText("Отключить" if online else "Подключить")
        self.firmware_btn.setEnabled(
            not online
            and not self.demo.isChecked()
            and self.adapter.currentData() in PROFILES
        )
        self.adapter.setEnabled(not online and not self.demo.isChecked())
        self.demo.setEnabled(not online)
        self.reset.setEnabled(
            not online
            and not self.demo.isChecked()
            and self.adapter.currentData() != "openocd"
        )
        self.log_btn.setEnabled(online and (not busy or recovering) and bool(self.plan))
        self.log_btn.setText("Остановить запись" if self.log else "Начать запись")
        for button, key, value in (
            (self.connect_btn, "connected", online),
            (self.log_btn, "recording", bool(self.log)),
        ):
            if button.property(key) != value:
                button.setProperty(key, value)
                button.style().unpolish(button)
                button.style().polish(button)
        night_ready = bool(self.plan) and not online and not busy
        self.night_btn.setEnabled(night_ready)
        self.night_action.setEnabled(night_ready)
        self.night_btn.setToolTip(
            "Непрерывная запись с анализом без сброса МК. Обычный интервал опроса не применяется."
            if night_ready
            else "Нажмите «Отключить», затем запустите ночное дежурство."
            if online or busy
            else "Добавьте переменную или выберите периферию. Подключаться вручную не нужно."
        )
        self.update_commands()
        for w in [
            self.folder_btn,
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
        if self.pending and self.operation == "recover":
            self.disconnect_device("Запись остановлена")
            return
        try:
            if self.log:
                path = self.log.path
                self.finish_log()
                self.status.setText(f"Сохранено • {path}")
            else:
                if not self.verify_trigger(
                    channel(g, k) for g, k, p in self.plan if not p.aggregate
                ):
                    return
                if not self.device or self.operation == "close":
                    return
                if self.cpu_action.isChecked() and not self.config["enabled"]:
                    self.status.setText("Для снимков ядра включите анализ аномалий")
                    return
                self.fault_active = False
                self.log = Recorder(
                    self.base,
                    ["", *self.selected()],
                    self.demo.isChecked(),
                    self.session_config(),
                )
                self.analysis = self.log.analysis
                self.status.setText(f"Запись • {self.log.path}")
                self.next_read = 0
        except OSError as e:
            self.status.setText(str(e))
        self.controls()

    def toggle(self):
        if not self.device and self.rejoin_night():
            return
        if self.device:
            self.disconnect_device("Отключено")
            return
        self.stop.clear()
        self.live.clear()
        key = self.adapter.currentData()
        try:
            self.device = (
                Demo()
                if self.demo.isChecked()
                else (Probe(key) if key in PROFILES else adapters.create(key))
            )
        except Exception as e:
            self.status.setText(str(e))
            return
        self.operation = "open"
        self.pending = self.executor.submit(self.device.open, self.reset.isChecked())
        self.status.setText("Подключение…")
        self.controls()

    def connection_label(self):
        d = self.device
        model = ("ST-Link " if isinstance(d, Probe) else "") + d.version
        return model + (f" • SWD {d.hz / 1e6:g} МГц" if d.hz else "")

    def disconnect_device(self, message):
        self.stop.set()
        try:
            self.finish_log()
        except OSError as e:
            message += f" • {e}"
        self.cpu_action.setChecked(False)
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
        name = self.variables.item(i, 0).data(Qt.UserRole)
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
        if hardware and self.watch[name].size not in (1, 2, 4):
            self.status.setText("DWT • выберите поле на 1, 2 или 4 байта")
            return
        if not self.verify_trigger([name, *descendants(self.watch, name)], True):
            return
        self.capture = Capture(
            name, self.watch[name], hardware, descendants(self.watch, name)
        )
        self.analysis = None
        if self.ring.isChecked():
            try:
                if "pv_trace" not in self.symbols:
                    raise ValueError(
                        "Добавьте probeview_trace.h в прошивку и пересоберите AXF с Debug Information"
                    )
                self.capture.ring = TraceRing(
                    self.symbols["pv_trace"], self.watch[name]
                )
            except ValueError as e:
                self.capture = None
                self.status.setText(str(e))
                return
        self.live.clear()
        self.capture.live = self.live
        self.capture.config = self.session_config()
        if self.capture.ring or self.coverage_config.get("name") not in {
            name,
            *self.capture.fields,
        }:
            self.capture.config["coverage"] = {}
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
        self.track_status.setText(f"{c.name} • {c.count} записей • {c.rate} чт/с")
        self.track_status.setToolTip(
            f"Макс. пауза {c.longest * 1000:.3f} мс • перегрузок {c.rejected}"
        )
        self.status.setText(f"{c.message} • {c.path or ''}")
        if c.latest:
            for _, _, name, _, value, raw in c.latest:
                self.variables.update_value(self.indices[name], value, raw)

    def poll(self):
        if self.log and not self.pending:
            try:
                self.log.guard.check()
            except disk_guard.DiskStop as error:
                self.disconnect_device(str(error))
                return
        self.resume_btn.setVisible(self.diagnostic.paused.is_set())
        if self.diagnostic.paused.is_set():
            self.status.setText("Ядро остановлено по условию")
        if self.capture:
            self.analysis = self.capture.analysis
        label = (
            f"Аномалии • {self.analysis.total}"
            if self.analysis
            else ("Анализ аномалий" if self.config["enabled"] else "Анализ выключен")
        )
        if self.analysis_btn.text() != label:
            self.analysis_btn.setText(label)
        self.variables.fade()
        self.registers.fade()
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
                if self.operation == "snapshot":
                    self.status.setText(f"Снимок ядра • {rows}")
                    self.live.publish([])
                    if self.analysis:
                        for signal in self.analysis.signals.values():
                            signal.exclude_pause(time.monotonic() - self.snapshot_start)
                elif self.operation == "recover":
                    self.status.setText("SWD восстановлена • Запись продолжается")
                    self.next_read = 0
                elif self.operation == "open":
                    self.status.setText(
                        "Демо • Подключено"
                        if self.demo.isChecked()
                        else self.connection_label()
                    )
                    self.next_read = 0
                elif self.operation == "read" and self.snapshot is self.plan:
                    if isinstance(rows, tuple):
                        rows, fault = rows
                    else:
                        fault = False
                    self.live.publish(rows)
                    for i, (g, _, _, _, value, raw) in enumerate(rows):
                        table, row = (
                            (self.registers, i - len(self.watch))
                            if g
                            else (self.variables, i)
                        )
                        table.update_value(row, value, raw)
                    if self.log and self.log is self.recording:
                        a = self.log.analysis
                        before = a.total if a else 0
                        self.log.write(rows)
                        if a and fault and not self.fault_active:
                            a.event(
                                "ICSR",
                                "HardFault",
                                "Активно исключение 3",
                                time.monotonic(),
                                a.stamp(),
                            )
                        self.fault_active = fault
                        hold = bool(
                            a and a.triggered and self.trigger_config.get("halt")
                        )
                        if a and (
                            hold or (self.cpu_action.isChecked() and a.total > before)
                        ):
                            directory = (
                                a.incident or self.log.path
                            ) / f"CPU_{a.total:05d}"
                            self.operation = "snapshot"
                            self.snapshot_start = time.monotonic()
                            self.diagnostic.release.clear()
                            self.pending = self.executor.submit(
                                self.diagnostic.run,
                                self.device,
                                directory,
                                self.sources[0],
                                hold,
                            )
                            self.controls()
                            return
            except Exception as e:
                if self.device:
                    if self.log and self.log.analysis and future.exception():
                        try:
                            self.live.publish([])
                            self.log.analysis.gap(str(e))
                            if self.operation == "read":
                                self.operation = "recover"
                                self.pending = self.executor.submit(
                                    reconnect, self.device, self.stop
                                )
                                self.status.setText(
                                    f"Нет данных • Повтор без сброса • {e}"
                                )
                                self.refresh()
                                return
                        except OSError:
                            pass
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
                sample,
                self.device,
                self.plan,
                self.stop,
                bool(self.log and self.log.analysis and self.cpu_action.isChecked()),
            )

    def closeEvent(self, event):
        self.timer.stop()
        self.diagnostic.release.set()
        for d in list(self.dialogs.values()):
            d.close()
        self.stop.set()
        jobs = (
            [self.pending]
            if self.pending and self.operation in ("snapshot", "close")
            else []
        )
        if self.device and self.operation != "close":
            jobs.append(self.executor.submit(self.device.close))
        self.executor.shutdown()
        for job in jobs:
            try:
                job.result()
            except Exception as error:
                QMessageBox.warning(
                    self,
                    "Проверьте состояние ядра",
                    f"МК мог остаться остановленным. {error}",
                )
        try:
            self.finish_log()
        finally:
            super().closeEvent(event)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--night-worker":
        import night

        sys.exit(night.run(Path(sys.argv[2]), Demo, sample))
    if getattr(sys, "frozen", False) and len(sys.argv) == 1:
        from update_engine import handoff

        from PySide6.QtCore import QSettings
        import recovery

        if not recovery.find(QSettings("ProbeView", "ProbeView")) and handoff():
            sys.exit(0)
    app = QApplication(sys.argv)
    if "--self-test" in sys.argv:
        from tempfile import TemporaryDirectory
        from PySide6.QtCore import QSettings

        sandbox = TemporaryDirectory()
        window = Monitor(
            QSettings(str(Path(sandbox.name) / "test.ini"), QSettings.IniFormat)
        )
        from keil import parser

        parser().parse(b"int main(void){}")
        import libusb_package
        from pyocd.probe.stlink.stlink import STLink
        from pyocd.probe.stlink.usb import STLinkUSBInterface

        if libusb_package.get_libusb1_backend() is None:
            sys.exit(2)
        window.demo.setChecked(True)
        if getattr(sys, "frozen", False):
            from tempfile import TemporaryDirectory
            from night import binary, launch
            from planner import make_sample

            make_sample(window.plan, binary("planner"))
            with TemporaryDirectory() as tmp:
                root, guard = launch(
                    tmp,
                    window.plan,
                    True,
                    "auto",
                    dict(enabled=True, learn=24, rules={}, disk_reserve_mib=16),
                )
                try:
                    for _ in range(250):
                        if (root / "heartbeat").exists() or guard.poll() is not None:
                            break
                        time.sleep(0.1)
                finally:
                    (root / "STOP").touch()
                    guard.wait(timeout=25)
                if (
                    guard.returncode
                    or not list(root.glob("*/morning.txt"))
                    or (root / "error.txt").exists()
                ):
                    sys.exit(3)
        window.close()
        sys.exit(0)
    window = Monitor()
    window.show()
    window.rejoin_night()
    sys.exit(app.exec())
