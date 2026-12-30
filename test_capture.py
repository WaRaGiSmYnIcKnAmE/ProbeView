from threading import Event
import pytest
from capture import Capture, DHCSR, DFSR, DEMCR, HALTED, COMP, CTRL, watchpoint
from symbols import Point

POINT = Point(0x20000008, 4, "I")


class Core:
    def __init__(self):
        self.mem = {0xE000ED00: 0xC600, CTRL: 2 << 28, POINT.address: 42}
        self.stop = Event()
        self.resumes = 0

    def read(self, a, n):
        return self.mem.get(a, 0).to_bytes(n, "little")

    def hit(self, reason):
        self.mem[DHCSR] = HALTED | 1
        self.mem[DFSR] = reason

    def write_debug(self, a, v):
        if a == DHCSR:
            if self.mem.get(a, 0) & HALTED:
                self.resumes += 1
                if self.resumes == 2:
                    self.stop.set()
                else:
                    self.hit(4)
                    return
            self.mem[a] = v & 1
        elif a == DFSR:
            self.mem[a] = self.mem.get(a, 0) & ~v
        elif a == COMP + 8 and v:
            self.mem[a] = v
            self.hit(4)
        else:
            self.mem[a] = v


def test_two_writes_same_value(tmp_path):
    dev = Core()
    c = Capture("counter", POINT, True)
    c.run(dev, dev.stop, tmp_path, False)
    assert c.count == dev.resumes == 2
    assert (c.path / "variables.txt").read_text().count("counter") == 2
    assert all(dev.mem[a] == 0 for a in [COMP, COMP + 4, COMP + 8, DHCSR, DEMCR])


def test_busy_and_foreign_stop():
    dev = Core()
    dev.mem[COMP + 8] = 5
    with pytest.raises(RuntimeError):
        with watchpoint(dev, POINT):
            pytest.fail()
    assert dev.mem[COMP + 8] == 5
    dev.mem[COMP + 8] = 0
    with watchpoint(dev, POINT):
        dev.hit(2)
    assert dev.resumes == 0 and dev.mem[DHCSR] & HALTED


def test_reconnect(tmp_path):
    stop = Event()

    class Lost:
        data = iter([1, 1, None, 1, 2])
        opened = []

        def read(self, a, n):
            v = next(self.data)
            if v is None:
                raise ConnectionError("SWD")
            if v == 2:
                stop.set()
            return v.to_bytes(n, "little")

        def open(self, reset):
            self.opened.append(reset)

        def close(self):
            pass

    dev = Lost()
    c = Capture("counter", POINT, False)
    c.run(dev, stop, tmp_path, False)
    assert c.count == 3 and dev.opened == [False]
    assert "Разрыв" in (c.path / "events.txt").read_text(encoding="utf-8")


def test_slow_log_does_not_block_probe(tmp_path, monkeypatch):
    from recorder import Recorder

    ready = Event()
    stop = Event()
    started = Event()
    original = Recorder.write

    def slow_write(log, rows, now=None):
        started.set()
        assert ready.wait(2)
        original(log, rows, now)

    monkeypatch.setattr(Recorder, "write", slow_write)

    class Burst:
        count = 0

        def read(self, a, n):
            self.count += 1
            if self.count == 2:
                assert started.wait(2)
            if self.count == 100:
                ready.set()
                stop.set()
            return self.count.to_bytes(n, "little")

    cap = Capture("x", POINT, False)
    cap.run(Burst(), stop, tmp_path, False)
    assert cap.count == 100
