"""Bounded resource monitoring for the recording process, independent of Qt."""

from collections import deque
from datetime import datetime
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import psutil


MIB = 1024**2
GIB = 1024**3


class SleepGuard:
    """Hold an idle sleep assertion. Start and release on the same thread."""

    def __init__(self):
        self.previous = None
        self.child = None

    def start(self):
        if sys.platform == "win32":
            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED, leaving display sleep enabled.
            state = ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
            if not state:
                raise OSError("SetThreadExecutionState")
            self.previous = state
        elif sys.platform == "darwin":
            # -w also releases the assertion after a worker crash.
            self.child = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def active(self):
        return self.previous is not None or (
            self.child is not None and self.child.poll() is None
        )

    def close(self):
        if self.previous is not None:
            ctypes.windll.kernel32.SetThreadExecutionState(self.previous)
            self.previous = None
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=2)
            self.child = None


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Health:
    """Call tick approximately once a second in the acquisition worker."""

    def __init__(self, path):
        self.path = Path(path)
        self.guard = SleepGuard()
        self.process = psutil.Process()
        self.history = deque(maxlen=11)
        self.warnings = {}
        self.peak_cpu = self.peak_ram = 0
        self.min_free = None
        self.status = "Нет замеров"
        self.closed = False

    def start(self):
        self.started = stamp()
        self.begin = time.monotonic()
        try:
            self.guard.start()
        except OSError:
            self.warnings["Нет защиты от автосна"] = self.started
        self.tick()

    def tick(self):
        now = time.monotonic()
        alerts = []
        if not self.guard.active():
            alerts.append("Нет защиты от автосна")
        try:
            cpu = self.process.cpu_percent()
            ram = self.process.memory_info().rss / MIB
            self.peak_cpu = max(cpu, self.peak_cpu)
            self.peak_ram = max(ram, self.peak_ram)
            usage = f"CPU {cpu:.0f}% • RAM {ram:.0f} МиБ"
        except (psutil.Error, OSError):
            usage = "CPU и RAM недоступны"
            ram = None
            alerts.append(usage)
        try:
            free = shutil.disk_usage(self.path).free
            self.min_free = free if self.min_free is None else min(free, self.min_free)
            disk = f"свободно {free / GIB:.2f} ГиБ"
            if free < GIB:
                alerts.append("Мало места")
        except OSError:
            free = None
            disk = "Диск недоступен"
            alerts.append(disk)

        # Estimate net depletion of this volume, including compression and
        # unrelated writers. Never rescan a growing session on the capture path.
        if not self.history or now - self.history[-1][0] >= 60:
            self.history.append((now, ram, free))
        start, _, initial = self.history[0]
        if free is not None and initial is not None and now - start >= 60:
            if initial > free:
                hours = free * (now - start) / (initial - free) / 3600
                disk += f" (~{hours:.2f} ч)"
                if hours < 1:
                    alerts.append("Место закончится менее чем через час")

        # Ignore warm-up jumps. Warn only on a sustained rise across samples.
        if len(self.history) == self.history.maxlen:
            sizes = [item[1] for item in self.history]
            if (
                None not in sizes
                and sizes[-1] - sizes[0] >= 64
                and sum(b > a for a, b in zip(sizes, sizes[1:])) >= 8
            ):
                alerts.append("Рост RAM, возможна утечка")

        for alert in alerts:
            if alert not in self.warnings:
                self.warnings[alert] = stamp()
        self.status = " • ".join([*alerts, usage, disk])
        return self.status

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.guard.close()
        except (OSError, subprocess.TimeoutExpired):
            self.warnings["Ошибка снятия запрета автосна"] = stamp()
        lines = [
            "Утренний отчёт ProbeView",
            f"Начало {self.started}",
            f"Окончание {stamp()}",
            f"Длительность {time.monotonic() - self.begin:.1f} с",
            f"Процесс записи • пики CPU {self.peak_cpu:.1f}% и RAM {self.peak_ram:.1f} МиБ",
            "100% CPU соответствует одному логическому ядру.",
            f"Последний замер • {self.status}",
            "Прогноз учитывает изменение свободного места на всём томе.",
        ]
        try:
            lines.append(
                (self.path / "disk_stop.txt").read_text(encoding="utf-8").strip()
            )
        except FileNotFoundError:
            pass
        if self.min_free is not None:
            lines.append(f"Минимум свободного места {self.min_free / GIB:.2f} ГиБ")
        lines.extend(f"{when} • {msg}" for msg, when in self.warnings.items())
        try:
            with (self.path / "summary.txt").open(encoding="utf-8") as summary:
                lines.extend(["", "Анализ событий", summary.read(16384)])
        except FileNotFoundError:
            lines.append("Сводка анализа недоступна.")
        from insights import explain

        lines.extend(["", explain(self.path, seconds=3)])
        temporary = self.path / "morning.txt.tmp"
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temporary.replace(self.path / "morning.txt")
