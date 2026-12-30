"""Read the optional single-producer firmware trace without writing target RAM."""

from struct import unpack, unpack_from
from symbols import Point, read_point

MASK = 0xFFFFFFFF


class TraceRing:
    def __init__(self, point, variable):
        if (
            not point.aggregate
            or point.address % 4
            or not 0x20000000 <= point.address < 0x40000000
        ):
            raise ValueError("Нужна структура pv_trace в RAM")
        if variable.size > 4 or variable.bits:
            raise ValueError("Буфер поддерживает объекты до 4 байт без битовых полей")
        self.point, self.variable = point, variable
        self.cursor = None
        self.lost = 0
        self.restarted = False

    def drain(self, dev):
        addr = self.point.address
        magic, n, target, width, head = unpack("<5I", dev.read(addr, 20))
        if (
            magic != 0x31545650
            or not 2 <= n <= 1024
            or n & (n - 1)
            or self.point.size != 20 + n * 12
        ):
            raise ValueError("Проверьте pv_trace и соответствие AXF прошивке")
        if not target:
            return []
        if (target, width) != (self.variable.address, self.variable.size):
            raise ValueError(
                f"PV_TRACE наблюдает другой объект • 0x{target:08X}, {width} Б"
            )
        if self.cursor is not None and (head - self.cursor) & MASK > 0x7FFFFFFF:
            self.cursor = None
            self.restarted = True
        if self.cursor is None:
            self.cursor = 0
        pending = (head - self.cursor) & MASK
        if pending > n:
            self.lost += pending - n
            self.cursor = (head - n) & MASK
            pending = n
        if not pending:
            return []
        # Read contiguous spans and then verify the oldest slot was not recycled.
        items = []
        first = addr + 20 + (self.cursor % n) * 12
        for start, count in [
            (self.cursor % n, min(pending, n - self.cursor % n)),
            (0, max(0, pending - (n - self.cursor % n))),
        ]:
            if not count:
                continue
            data = read_point(dev, Point(addr + 20 + 12 * start, count * 12, "struct"))
            for offset in range(0, len(data), 12):
                seq, ms, value = unpack_from("<III", data, offset)
                if seq != ((self.cursor + len(items) + 1) & MASK):
                    return []
                items.append((seq, ms, value.to_bytes(4, "little")[:width]))
        if int.from_bytes(dev.read(first, 4), "little") != items[0][0]:
            return []
        self.cursor = head
        return items
