import json
import time
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout
from analysis_engine import channel
from night import launch


class Duty(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Ночное дежурство")
        self.setModal(True)
        self.setMinimumWidth(530)
        box = QVBoxLayout(self)
        self.info = QLabel("Подключение без сброса…")
        self.values = QLabel()
        self.location = QLabel()
        for label in (self.info, self.values, self.location):
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            box.addWidget(label)
        self.button = QPushButton("Остановить и сохранить отчёт")
        self.button.clicked.connect(self.reject)
        box.addWidget(self.button)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.root, self.child = launch(
            parent.base,
            parent.plan,
            parent.demo.isChecked(),
            parent.adapter.currentData(),
            dict(parent.session_config(), enabled=True),
        )
        self.location.setText(str(self.root))
        self.timer.start(1000)

    def refresh(self):
        try:
            stamp, text, rows = json.loads(
                (self.root / "heartbeat").read_text(encoding="utf-8")
            )
            stale = time.time_ns() - stamp > 5_000_000_000
            self.info.setText(("Ожидание данных • " if stale else "") + text)
            self.values.setText(
                "\n".join(
                    f"{channel(g, n)}   {value}" for g, _, n, _, value, _ in rows[:8]
                )
                if not stale
                else ""
            )
        except (OSError, ValueError):
            pass
        code = self.child.poll()
        if code is not None:
            self.timer.stop()
            if (
                code
                or (self.root / "error.txt").exists()
                or not (self.root / "STOP").exists()
            ):
                self.info.setText(
                    "Запись прервана. Проверьте error.txt, worker.txt и watchdog.txt.\n"
                    + self.info.text()
                )
                self.button.setText("Закрыть")
                self.button.setEnabled(True)
            else:
                self.parent().status.setText(f"Ночная запись • {self.root}")
                self.accept()

    def reject(self):
        if self.child.poll() is None:
            try:
                (self.root / "STOP").touch()
            except OSError as e:
                self.info.setText(str(e))
                return
            self.button.setText("Сохранение…")
            self.button.setEnabled(False)
            return
        super().reject()
