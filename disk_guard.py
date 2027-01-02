"""Soft space limit shared by every stream in a recording session."""

from datetime import datetime
import shutil
import time

MIB = 1024**2
DEFAULT = 256
KEY = "disk_reserve_mib"


def reserve_mib(value):
    try:
        mib = int(value)
    except (ValueError, OverflowError, TypeError):
        return DEFAULT
    return mib if 16 <= mib <= 1_048_576 else DEFAULT


def configure(parent):
    from PySide6.QtWidgets import QInputDialog

    value, ok = QInputDialog.getInt(
        parent,
        "Защита диска",
        "Останавливать запись при остатке на диске (МиБ).\n"
        "Порог применяется к новым сеансам. Журналы не удаляются.",
        reserve_mib(parent.preferences.value(KEY, DEFAULT)),
        16,
        1_048_576,
        16,
    )
    if ok:
        parent.preferences.setValue(KEY, value)


class DiskStop(OSError):
    """Terminal recording condition. Reconnecting the probe cannot fix it."""


class DiskGuard:
    def __init__(self, path, config):
        self.path = path
        self.reserve = reserve_mib((config or {}).get(KEY)) * MIB
        self.reason = ""
        self.due = 0
        self.budget = 0
        self.check()

    def check(self, size=0):
        if self.reason:
            raise DiskStop(self.reason)
        now = time.monotonic()
        if now < self.due and self.budget >= size:
            self.budget -= size
            return
        try:
            free = shutil.disk_usage(self.path).free
        except OSError as error:
            self.stop(f"Невозможно проверить свободное место • {error}")
        if free - size <= self.reserve:
            self.stop(
                f"Мало места • свободно {free / MIB:.2f} МиБ • резерв {self.reserve // MIB} МиБ"
            )
        # Limit filesystem calls even in a tight acquisition loop.
        self.budget = min(256 * 1024, free - self.reserve - size - 1)
        self.due = now + 1

    def stop(self, reason):
        self.reason = f"Запись остановлена • {reason} • {self.path}"
        try:
            (self.path / "disk_stop.txt").write_text(
                datetime.now().astimezone().isoformat() + "\n" + self.reason + "\n",
                encoding="utf-8",
            )
        except OSError:
            self.reason += " • Не удалось записать disk_stop.txt"
        raise DiskStop(self.reason)
