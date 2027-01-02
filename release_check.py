"""Opt-in GitHub Releases notification. Installation is a separate opt-in."""

import json
import re
import time
import sys

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest

VERSION = "1.1.0-dev"
REPO = "WaRaGiSmYnIcKnAmE/ProbeView"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"
LIMIT = 512 * 1024


def version_key(text):
    match = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})(-dev)?", text, re.ASCII)
    if not match:
        raise ValueError("version")
    return (*map(int, match.groups()[:3]), not match[4])


def latest(payload):
    data = json.loads(payload)
    if (
        not isinstance(data, dict)
        or data.get("draft") is not False
        or data.get("prerelease") is not False
    ):
        raise ValueError("unstable")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v") or not version_key(tag)[-1]:
        raise ValueError("tag")
    return tag


class ReleaseCheck(QObject):
    def __init__(self, menu, settings, button=None):
        super().__init__(menu)
        self.settings = settings
        self.button = button
        self.network = None
        self.menu = menu.addMenu("Обновления ProbeView")
        self.menu.addAction(f"Установлена версия {VERSION}").setEnabled(False)
        self.status = self.menu.addAction("Нет данных о релизах")
        self.status.setEnabled(False)
        self.manual = self.menu.addAction("Проверить сейчас")
        self.manual.triggered.connect(self.check)
        self.auto = auto = self.menu.addAction(
            "Проверять GitHub при запуске раз в сутки"
        )
        auto.setCheckable(True)
        auto.setChecked(settings.value("updates/auto", False, type=bool))
        auto.toggled.connect(self.toggle)
        self.open = self.menu.addAction("Открыть релизы на GitHub")
        self.open.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES)))
        self.installer = None
        if getattr(sys, "frozen", False) and button is not None:
            from update_ui import Installer

            self.installer = Installer(self)
        tag = settings.value("updates/tag", "", type=str)
        if tag:
            try:
                self.display(tag)
            except ValueError:
                pass
        if auto.isChecked():
            QTimer.singleShot(1000, self, self.scheduled)

    def toggle(self, enabled):
        self.settings.setValue("updates/auto", enabled)
        if not enabled and self.installer:
            self.installer.auto.setChecked(False)
        if enabled:
            self.scheduled()

    def scheduled(self):
        previous = self.settings.value("updates/last", 0, type=int)
        if (
            self.settings.value("updates/auto", False, type=bool)
            and not 0 <= time.time() - previous < 86400
        ):
            self.check()

    def check(self):
        if not self.manual.isEnabled():
            return
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        self.manual.setEnabled(False)
        self.status.setText("Проверяем GitHub…")
        request = QNetworkRequest(QUrl(API))
        request.setRawHeader(b"User-Agent", b"ProbeView")
        request.setTransferTimeout(8000)
        request.setAttribute(
            QNetworkRequest.RedirectPolicyAttribute,
            QNetworkRequest.ManualRedirectPolicy,
        )
        reply = self.network.get(request)
        reply.setReadBufferSize(LIMIT + 1)
        reply.readyRead.connect(
            lambda: reply.abort() if reply.bytesAvailable() > LIMIT else None
        )
        reply.finished.connect(self.finished)
        QTimer.singleShot(12000, reply, reply.abort)

    def finished(self):
        reply = self.sender()
        try:
            if (
                reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 200
                or reply.error() != reply.NetworkError.NoError
            ):
                raise ValueError("network")
            tag = latest(bytes(reply.readAll()))
            self.settings.setValue("updates/last", int(time.time()))
            self.settings.setValue("updates/tag", tag)
            self.display(tag, online=True)
        except (ValueError, RecursionError):
            self.status.setText("Проверка не удалась. Повторите позже")
        finally:
            reply.deleteLater()
            self.manual.setEnabled(True)

    def display(self, tag, online=False):
        if self.installer:
            self.installer.offer(tag, online)
        newer = version_key(tag) > version_key(VERSION)
        self.status.setText(f"Последний стабильный релиз {tag}")
        self.menu.setTitle(
            f"Доступна ProbeView {tag}" if newer else "Обновления ProbeView"
        )
        if self.button is not None:
            self.button.setText("Инструменты •" if newer else "Инструменты")
            self.button.setToolTip(f"Доступна ProbeView {tag}" if newer else "")
