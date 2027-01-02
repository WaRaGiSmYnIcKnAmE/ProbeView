"""Stage updates during idle periods and switch only at the next launch."""

from concurrent.futures import ThreadPoolExecutor
import urllib.error
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
import update_engine as engine
import recovery


def idle(window):
    return not any(
        (
            window.device,
            window.pending,
            window.log,
            window.capture,
            window.dialogs,
            QApplication.activeModalWidget(),
            recovery.find(window.preferences),
        )
    )


class Installer:
    def __init__(self, check):
        self.check = check
        self.window = check.parent().parent()
        self.timer = QTimer(check)
        self.timer.timeout.connect(self.done)
        self.future = None
        self.tag = None
        menu = check.menu
        self.install = menu.addAction("Установить при следующем запуске")
        self.install.setEnabled(False)
        self.install.triggered.connect(lambda: self.request(False))
        self.auto = menu.addAction("Автоустановка подписанных обновлений")
        self.auto.setCheckable(True)
        self.auto.setChecked(check.settings.value("updates/install", False, type=bool))
        self.auto.toggled.connect(self.toggle)
        self.rollback = menu.addAction("Вернуться к исходной сборке")
        self.rollback.setEnabled(engine.selected() is not None)
        self.rollback.triggered.connect(self.undo)
        self.info = menu.addAction("Установка после перезапуска")
        self.info.setVisible(False)
        self.info.setEnabled(False)

    def toggle(self, on):
        self.check.settings.setValue("updates/install", on)
        if on:
            self.check.auto.setChecked(True)
            if self.tag:
                self.request(True)

    def offer(self, tag, online):
        try:
            engine.package(tag)
        except ValueError:
            self.install.setEnabled(False)
            self.tag = None
            return
        self.tag = tag
        active = engine.selected()
        if active and active.name.startswith(tag + "-"):
            self.message("Обновление готово. Перезапустите ProbeView")
            return
        self.install.setEnabled(self.future is None)
        if online and self.auto.isChecked():
            self.request(True)

    def message(self, text):
        self.info.setText(text)
        self.info.setVisible(True)

    def request(self, automatic):
        if not self.tag or self.future is not None:
            return
        if not idle(self.window):
            self.message("Отключите плату и закройте окна инструментов")
            return
        if (
            not automatic
            and QMessageBox.question(
                self.window,
                "Обновление ProbeView",
                f"Скачать {self.tag} и проверить подпись? Версия сменится при следующем запуске.",
            )
            != QMessageBox.Yes
        ):
            return
        self.automatic = automatic
        self.requested_tag = self.tag
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = self.pool.submit(engine.prepare, self.tag)
        self.install.setEnabled(False)
        self.rollback.setEnabled(False)
        self.message("Загрузка и проверка пакета…")
        self.timer.start(500)

    def done(self):
        if not self.future.done():
            return
        if not idle(self.window):
            self.message("Ожидание окончания работы с платой")
            return
        self.timer.stop()
        try:
            folder = self.future.result()
            if (
                self.automatic and not self.auto.isChecked()
            ) or self.tag != self.requested_tag:
                raise ValueError("Установка отменена, настройки или версия изменились")
            engine.activate(folder)
            message = "Готово. Перезапустите ProbeView после окончания работы."
        except Exception as error:
            message = (
                "Нет подписанного пакета для этой версии."
                if isinstance(error, urllib.error.HTTPError) and error.code == 404
                else f"Не удалось обновить приложение. {error}"
            )
            self.install.setEnabled(True)
        self.future = None
        self.pool.shutdown(wait=False)
        self.message(message)
        self.rollback.setEnabled(engine.selected() is not None)
        if not self.automatic:
            QMessageBox.information(self.window, "Обновление ProbeView", message)

    def undo(self):
        if not idle(self.window):
            self.message("Завершите запись и отключите плату")
            return
        try:
            engine.activate(None)
        except OSError as e:
            self.message(str(e))
            return
        self.auto.setChecked(False)
        self.rollback.setEnabled(False)
        self.install.setEnabled(bool(self.tag))
        self.message("При следующем запуске откроется исходная сборка")
