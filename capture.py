"""One acquisition thread owns the probe, including every debug register access."""

from contextlib import contextmanager, suppress, nullcontext
from datetime import datetime
from symbols import read_point
import time
from queue import Queue, Full, Empty
from threading import Thread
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
        self.live = None
        self.ring = None
        self.ring_resets = 0
        self.rate = 0
        self.longest = 0
        self.rejected = 0
        self.failure = None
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
            with log.stream("events.txt") as events:

                def note(text):
                    self.message = text
                    events.write(f"{stamp()}\t{self.count}\t{text}\n")

                mode = (
                    "Буфер МК" if self.ring else ("DWT" if self.hardware else "Опрос")
                )
                note(f"{self.name} • {mode} • {getattr(dev, 'hz', 0)} Гц")
                queue = Queue(maxsize=min(8192, max(32, 8_388_608 // self.point.size)))

                def consume():
                    try:
                        self.process(queue, log, note)
                    except Exception as e:
                        self.failure = e
                        stop.set()

                thread = Thread(target=consume)
                thread.start()
                try:
                    try:
                        if self.hardware:
                            with watchpoint(dev, self.point) as slot:
                                self.loop(dev, stop, queue, slot)
                        else:
                            self.loop(dev, stop, queue, None)
                    finally:
                        while thread.is_alive():
                            try:
                                queue.put(None, timeout=0.1)
                                break
                            except Full:
                                pass
                        thread.join()
                    if self.failure:
                        raise self.failure
                except Exception as e:
                    note(f"Ошибка • {e}")
                    raise
                if self.ring:
                    report = (
                        f"PV_TRACE • записано {self.count} • потеряно при переполнении {self.ring.lost}"
                        f" • сбросов буфера {self.ring_resets}"
                    )
                    note(report)
                    (self.path / "coverage.txt").write_text(
                        report + "\nПотери могут включать записи до подключения.\n",
                        encoding="utf-8",
                    )
                note(
                    f"Остановлено • максимальная пауза чтений {self.longest * 1000:.3f} мс • переполнений очереди {self.rejected}"
                )
        finally:
            log.close()

    def process(self, queue, log, note):
        p = self.point
        with log.stream("trace.txt") if self.ring else nullcontext() as trace:
            if trace:
                trace.write("seq\tms\thex\n")
            while True:
                try:
                    item = queue.get(timeout=1)
                except Empty:
                    log.guard.check()
                    continue
                log.guard.check()
                if item is None:
                    return
                kind, now, wall, data = item
                if kind == "tick":
                    if self.analysis:
                        self.analysis.tick(now)
                    continue
                if kind != "data":
                    if kind == "gap" and self.live:
                        self.live.publish([], now)
                    if kind == "gap" and self.analysis:
                        self.analysis.gap(data)
                    note(data)
                    continue
                if trace:
                    seq, ms, raw = data
                    trace.write(f"{seq}\t{ms}\t{raw[::-1].hex()}\n")
                else:
                    raw = data
                timestamp = (
                    datetime.fromtimestamp(wall)
                    .astimezone()
                    .isoformat(timespec="microseconds")
                )
                rows = [p.row(self.name, raw, timestamp)]
                for name, field in self.fields.items():
                    offset = field.address - p.address
                    rows.append(
                        field.row(name, raw[offset : offset + field.size], timestamp)
                    )
                if self.live:
                    self.live.publish(rows, now)
                log.write(rows, now)
                self.latest = rows
                self.count += 1

    def loop(self, dev, stop, queue, slot):
        p = self.point
        previous = None
        start = last = time.monotonic()
        reads = 0
        heartbeat = start + 60
        next_tick = start + 0.1
        previous_ms = None
        event_time = None

        def emit(kind, data, when=None):
            now = time.monotonic() if when is None else when
            item = (kind, now, time.time(), data)
            try:
                queue.put_nowait(item)
            except Full:
                self.rejected += 1
                while not self.failure:
                    try:
                        queue.put(item, timeout=0.05)
                        break
                    except Full:
                        pass

        emit(
            "note",
            "Буфер МК"
            if self.ring
            else ("Ожидание записи DWT" if slot else "Быстрый опрос"),
        )
        while not stop.is_set():
            now = time.monotonic()
            self.longest = max(self.longest, now - last)
            last = now
            if now - start >= 1:
                self.rate = round(reads / (now - start))
                reads = 0
                start = now
            if self.analysis and not self.ring and now >= next_tick:
                emit("tick", None)
                next_tick = now + 0.1
            if now >= heartbeat:
                if slot and word(dev, slot + 8) & 15 != 6:
                    raise RuntimeError("Точка DWT отключена")
                emit(
                    "note",
                    f"{self.rate} чт/с • макс. пауза {self.longest * 1000:.3f} мс • перегрузок {self.rejected}",
                )
                heartbeat = now + 60
            reads += 1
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
                    if self.ring:
                        lost = self.ring.lost
                        batch = self.ring.drain(dev)
                        if self.ring.restarted or self.ring.lost > lost:
                            emit(
                                "gap",
                                f"Буфер МК • сброс {self.ring.restarted}, потеряно {self.ring.lost - lost}",
                            )
                            self.ring_resets += int(self.ring.restarted)
                            self.ring.restarted = False
                            previous_ms = None
                        if batch:
                            received = time.monotonic()
                        elif (
                            self.analysis
                            and previous_ms is not None
                            and now >= next_tick
                        ):
                            emit("tick", None, event_time + now - received)
                            next_tick = now + 0.1
                        for seq, ms, raw in batch:
                            if previous_ms is None:
                                event_time = time.monotonic()
                            else:
                                event_time += ((ms - previous_ms) & 0xFFFFFFFF) / 1000
                            previous_ms = ms
                            emit("data", (seq, ms, raw), event_time)
                        continue
                    raw = read_point(dev, p)
                except ValueError:
                    raise
                except Exception as e:
                    emit("gap", f"Разрыв связи • {e} • Повтор без сброса")
                    previous = previous_ms = None
                    delay = 0.01
                    while not stop.is_set():
                        with suppress(Exception):
                            dev.close()
                        if stop.wait(delay):
                            return
                        try:
                            dev.open(False)
                            break
                        except Exception:
                            delay = min(0.25, delay * 2)
                    if stop.is_set():
                        return
                    emit("note", "Связь восстановлена")
                    continue
                current = p.extract(raw)
                if current == previous:
                    continue
                previous = current
            emit("data", raw)
