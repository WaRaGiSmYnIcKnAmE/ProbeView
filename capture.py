"""One acquisition thread owns the probe, including every debug register access."""

from contextlib import contextmanager, suppress
from datetime import datetime
from symbols import read_point
import time
from typing import Protocol

DHCSR, DEMCR, DFSR = 0xE000EDF0, 0xE000EDFC, 0xE000ED30
CTRL, COMP = 0xE0001000, 0xE0001020
KEY, HALTED, TRACE = 0xA05F0000, 1 << 17, 1 << 24


class Adapter(Protocol):
    def open(self, reset: bool) -> None: ...
    def close(self) -> None: ...
    def read(self, address: int, size: int) -> bytes: ...


class DebugAdapter(Adapter, Protocol):
    def write_debug(self, address: int, value: int) -> None: ...


def word(dev, address):
    return int.from_bytes(dev.read(address, 4), "little")


def resume_hit(dev):
    # Never resume a breakpoint, vector catch or a manual halt.
    reason = word(dev, DFSR) & 31
    # All other comparators were checked idle before arming.
    if reason != 4:
        raise RuntimeError(
            f"Другая остановка ядра (DFSR={reason:#x}). Ядро оставлено остановленным."
        )
    dev.write_debug(DFSR, 4)
    dev.write_debug(DHCSR, KEY | 1)


@contextmanager
def watchpoint(dev: DebugAdapter, point):
    if (
        point.size not in (1, 2, 4)
        or point.address % point.size
        or not 0x20000000 <= point.address < 0x40000000
    ):
        raise ValueError(
            "DWT требует выровненную переменную SRAM размером 1, 2 или 4 байта"
        )
    part = (word(dev, 0xE000ED00) >> 4) & 0xFFF
    if part not in (0xC20, 0xC60, 0xC23, 0xC24, 0xC27):
        raise ValueError("Неподдерживаемая версия DWT. Используйте быстрый опрос.")
    before = word(dev, DHCSR)
    if before & (HALTED | 0x2E):
        raise RuntimeError("Для DWT требуется работающее ядро без пошаговой отладки")
    original = word(dev, DEMCR)
    write = dev.write_debug
    try:
        if not before & 1:
            write(DHCSR, KEY | 1)
        if not original & TRACE:
            write(DEMCR, original | TRACE)
        count = word(dev, CTRL) >> 28
        if not count or not word(dev, DHCSR) & 1:
            raise RuntimeError("Аппаратные точки наблюдения недоступны")
        slot = COMP
        if any(word(dev, COMP + i * 16 + 8) & 15 for i in range(count)):
            raise RuntimeError("DWT занят другим отладчиком")
        old_addr, old_mask = word(dev, slot), word(dev, slot + 4)
        mask = point.size.bit_length() - 1
        try:
            write(slot, point.address)
            write(slot + 4, mask)
            if word(dev, slot) != point.address or word(dev, slot + 4) != mask:
                raise RuntimeError("DWT не поддерживает этот адрес или размер")
            write(DFSR, 31)  # clear sticky causes from earlier sessions
            write(slot + 8, 6)
            if word(dev, slot + 8) & 15 != 6:
                raise RuntimeError("DWT не принял точку наблюдения")
            yield slot
        finally:
            # Disable before checking the last hit to avoid a new halt during teardown.
            write(slot + 8, 0)
            try:
                if word(dev, DHCSR) & HALTED and word(dev, DFSR) & 31 == 4:
                    write(DFSR, 4)
                    write(DHCSR, KEY | 1)
            finally:
                write(slot, old_addr)
                write(slot + 4, old_mask)
    finally:
        if not original & TRACE:
            write(DEMCR, original)
        if not before & 1 and not word(dev, DHCSR) & HALTED:
            write(DHCSR, KEY)


def stamp():
    return datetime.now().astimezone().isoformat(timespec="microseconds")


class Capture:
    def __init__(self, name, point, hardware, fields=None):
        self.config = self.analysis = None
        self.fields = fields or {}
        self.name, self.point, self.hardware = name, point, hardware
        self.latest = None
        self.count = 0
        self.message = "Запуск…"
        self.path = None

    def run(self, dev: Adapter, stop, base, demo):
        from recorder import Recorder

        log = Recorder(base, [""], demo, self.config)
        self.analysis = log.analysis
        self.path = log.path
        try:
            with (log.path / "events.txt").open(
                "x", encoding="utf-8", buffering=1
            ) as events:

                def note(text):
                    self.message = text
                    events.write(f"{stamp()}\t{self.count}\t{text}\n")

                note(
                    f"{self.name} • {'DWT' if self.hardware else 'Опрос'} • {getattr(dev, 'hz', 0)} Гц"
                )
                try:
                    if self.hardware:
                        with watchpoint(dev, self.point) as slot:
                            self.loop(dev, stop, log, note, slot)
                    else:
                        self.loop(dev, stop, log, note, None)
                except Exception as e:
                    note(f"Ошибка • {e}")
                    raise
                note("Остановлено")
        finally:
            log.close()

    def loop(self, dev, stop, log, note, slot):
        p = self.point
        previous = None
        heartbeat = time.monotonic() + 60
        note("Ожидание записи DWT" if slot else "Быстрый опрос")
        next_tick = time.monotonic() + 0.1
        while not stop.is_set():
            if self.analysis and time.monotonic() >= next_tick:
                self.analysis.tick()
                next_tick = time.monotonic() + 0.1
            if time.monotonic() >= heartbeat:
                if slot and word(dev, slot + 8) & 15 != 6:
                    raise RuntimeError("Точка DWT отключена")
                note("Наблюдение активно")
                heartbeat = time.monotonic() + 60
            if slot:
                state = word(dev, DHCSR)
                if not state & 1 or state & (1 << 25):
                    raise RuntimeError("Сброс или потеря DWT. Проверьте МК")
                if not state & HALTED:
                    continue
                try:
                    raw = read_point(dev, p)
                finally:
                    resume_hit(dev)
            else:
                try:
                    raw = read_point(dev, p)
                except Exception as e:
                    if self.analysis:
                        self.analysis.gap(str(e))
                    note(f"Разрыв связи • {e} • Повтор без сброса")
                    previous = None
                    while not stop.is_set():
                        with suppress(Exception):
                            dev.close()
                        if stop.wait(0.25):
                            return
                        try:
                            dev.open(False)
                            break
                        except Exception:
                            continue
                    if stop.is_set():
                        return
                    note("Связь восстановлена")
                    continue
                current = p.extract(raw)
                if current == previous:
                    continue
                previous = current
            timestamp = stamp()
            rows = [p.row(self.name, raw, timestamp)]
            for name, field in self.fields.items():
                offset = field.address - p.address
                rows.append(
                    field.row(name, raw[offset : offset + field.size], timestamp)
                )
            log.write(rows)
            self.latest = rows
            self.count += 1
