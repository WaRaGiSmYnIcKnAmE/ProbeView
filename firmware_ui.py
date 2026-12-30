"""STLinkUpgrade is launched interactively, without unattended flashing flags."""

from pathlib import Path
import shutil
import sys
from PySide6.QtCore import QTimer, QUrl, QProcess
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QMessageBox,
    QFileDialog,
)
from firmware import DOWNLOAD, check


class FirmwareDialog(QDialog):
    def __init__(self, parent, profile, executor):
        super().__init__(parent)
        self.profile = profile
        self.executor = executor
        self.prefs = parent.preferences
        self.setWindowTitle("Прошивка ST-Link")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.refresh = QPushButton("Проверить версии")
        self.refresh.clicked.connect(self.query)
        self.upgrade = QPushButton("Обновить прошивку…")
        self.upgrade.clicked.connect(self.launch)
        download = QPushButton("Скачать STLinkUpgrade с сайта ST")
        download.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(DOWNLOAD)))
        for btn in (self.refresh, self.upgrade, download):
            layout.addWidget(btn)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.result)
        self.query()

    def query(self):
        self.refresh.setEnabled(False)
        self.upgrade.setEnabled(False)
        self.info.setText("Проверяю USB и бюллетень ST RN0093…")
        self.pending = self.executor.submit(check, self.profile)
        self.timer.start(100)

    def result(self):
        if not self.pending.done():
            return
        self.timer.stop()
        try:
            self.info.setText(self.pending.result())
        except Exception as e:
            self.info.setText(str(e))
        self.refresh.setEnabled(True)
        self.upgrade.setEnabled(True)
        self.adjustSize()

    def launch(self):
        warning = (
            "Выбран Mini. Официальная прошивка может вывести клон из строя."
            if self.profile == "mini"
            else "У клонов обновление может вывести адаптер из строя. Проверьте модель и серийный номер."
        )
        if (
            QMessageBox.warning(
                self,
                "Обновление ST-Link",
                warning
                + "\n\nОставьте подключённым только нужный адаптер. Не отключайте USB во время прошивки. Продолжить в официальной STLinkUpgrade?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        file, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите официальную STLinkUpgrade",
            self.prefs.value("upgrader", ""),
            "STLinkUpgrade (*.exe *.jar)"
            if sys.platform == "win32"
            else "STLinkUpgrade (*.jar)",
        )
        if not file:
            return
        path = Path(file)
        if path.name.lower() not in (
            "st-linkupgrade.exe",
            "stlinkupgrade.exe",
            "stlinkupgrade.jar",
            "st-linkupgrade.jar",
        ):
            QMessageBox.warning(
                self,
                "ST-Link",
                "Выберите ST-LinkUpgrade.exe или STLinkUpgrade.jar из пакета STSW-LINK007.",
            )
            return
        self.prefs.setValue("upgrader", file)
        if path.suffix.lower() == ".jar":
            binary = shutil.which("javaw" if sys.platform == "win32" else "java")
            args = ["-jar", file]
        else:
            binary, args = file, []
        if not binary:
            QMessageBox.warning(
                self, "ST-Link", "Не найдена Java. Для JAR установите Java 8 или новее."
            )
            return
        process = QProcess(self)
        process.setWorkingDirectory(str(path.parent))
        process.start(binary, args)
        if not process.waitForStarted(3000):
            QMessageBox.warning(self, "ST-Link", process.errorString())
            return
        self.process = process
        self.refresh.setEnabled(False)
        self.upgrade.setEnabled(False)
        self.info.setText(
            "Проверьте устройство в STLinkUpgrade. После завершения закройте утилиту и повторите проверку версий."
        )
        process.finished.connect(self.finished_upgrade)

    def finished_upgrade(self, code, status):
        self.refresh.setEnabled(True)
        self.upgrade.setEnabled(True)
        self.info.setText(
            "Утилита закрыта. Переподключите ST-Link и проверьте версии."
            if not code
            else "Утилита завершилась с ошибкой. Проверьте установку STLinkUpgrade и Java."
        )

    def done(self, result):
        if hasattr(self, "process") and self.process.state() != QProcess.NotRunning:
            QMessageBox.information(
                self, "ST-Link", "Сначала завершите работу в STLinkUpgrade."
            )
            return
        super().done(result)
