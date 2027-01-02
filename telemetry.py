"""Receive newline-delimited telemetry from a local UART or USB CDC device."""

from datetime import datetime
import json
import math
import re
import serial
from serial.tools import list_ports
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)
from recorder import Recorder
import disk_guard
from sessions import Live


def decode(line):
    values = json.loads(line.decode("utf-8"))
    if not isinstance(values, dict) or not 1 <= len(values) <= 128:
        raise ValueError("Ожидается объект JSON")
    stamp = datetime.now().astimezone().isoformat(timespec="microseconds")
    rows = []
    for key, v in values.items():
        if (
            not re.fullmatch(r"[a-zA-Z_]\w*(?:\.\w+|\[\d+\])*", key)
            or type(v) not in (int, float)
            or not math.isfinite(v)
        ):
            raise ValueError("Ожидаются имена и конечные числа")
        rows.append(("", stamp, key, "UART", str(v), hex(v) if type(v) == int else ""))
    return rows


class TelemetryDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Телеметрия • UART / USB CDC")
        self.resize(690, 440)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                'Один объект JSON на строку (UTF-8, LF)   {"temp": 25.1, "state": 1}'
            )
        )
        row = QHBoxLayout()
        self.port = QComboBox()
        self.rate = QComboBox()
        self.rate.addItems(
            ["115200", "9600", "38400", "57600", "230400", "460800", "921600"]
        )
        self.refresh = QPushButton("Обновить")
        self.refresh.clicked.connect(self.discover)
        self.start = QPushButton("Начать запись")
        self.start.clicked.connect(self.toggle)
        for widget in (self.port, self.rate, self.refresh, self.start):
            row.addWidget(widget)
        layout.addLayout(row)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(150)
        layout.addWidget(self.view)
        self.info = QLabel(
            "Запись в отдельную папку. При открытии порта возможен импульс DTR."
        )
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.link = self.log = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.receive)
        self.live = Live()
        self.discover()

    def discover(self):
        self.port.clear()
        for p in list_ports.comports():
            self.port.addItem(p.device + " • " + p.description, p.device)
        self.start.setEnabled(bool(self.port.count()))

    def toggle(self):
        if self.link:
            self.finish()
            return
        try:
            self.link = serial.Serial(
                port=None, baudrate=int(self.rate.currentText()), timeout=0
            )
            self.link.dtr = self.link.rts = False
            self.link.port = self.port.currentData()
            self.link.open()
            self.log = Recorder(
                self.parent().base,
                [""],
                config={
                    "enabled": True,
                    "learn": 24,
                    "rules": {},
                    disk_guard.KEY: self.parent().preferences.value(disk_guard.KEY),
                },
            )
            self.info.setText(str(self.log.path))
        except Exception as e:
            self.finish()
            self.info.setText(str(e))
            return
        self.bad = 0
        self.pending = b""
        self.discard = False
        self.start.setText("Остановить")
        for w in (self.port, self.rate, self.refresh):
            w.setEnabled(False)
        self.timer.start(30)

    def receive(self):
        try:
            self.log.guard.check()
            pieces = (self.pending + self.link.read(4096)).split(b"\n")
            self.pending = pieces.pop()
            for piece in pieces:
                if self.discard:
                    self.discard = False
                    continue
                try:
                    if len(piece) > 8192:
                        raise ValueError()
                    rows = decode(piece)
                except (ValueError, RecursionError, OverflowError):
                    self.bad += 1
                    continue
                self.log.write(rows)
                self.live.publish(rows)
                self.view.appendPlainText(piece.decode("utf-8").strip())
            if len(self.pending) > 8192:
                if not self.discard:
                    self.bad += 1
                self.discard = True
                self.pending = b""
            if pieces:
                self.info.setText(
                    f"{self.log.path} • пропущено строк {self.bad} • {self.log.analysis.status()}"
                )
        except Exception as e:
            self.finish()
            self.info.setText(str(e))

    def finish(self):
        self.timer.stop()
        for obj in (self.link, self.log):
            if obj:
                try:
                    obj.close()
                except OSError as e:
                    self.info.setText(str(e))
        self.link = self.log = None
        for w in (self.port, self.rate, self.refresh):
            w.setEnabled(True)
        self.start.setText("Начать запись")

    def done(self, result):
        self.finish()
        super().done(result)
