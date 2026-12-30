import struct
import shutil
import subprocess
from pathlib import Path
from threading import Event
import pytest
from symbols import Point
from trace_ring import TraceRing
from capture import Capture

BASE = 0x20000000
VAR = Point(BASE + 800, 4, "I")


class Memory:
    def __init__(self):
        self.data = bytearray(20 + 4 * 12)
        struct.pack_into("<5I", self.data, 0, 0x31545650, 4, VAR.address, 4, 0)
        self.stop = Event()

    def read(self, a, n):
        if n == 4:
            self.stop.set()
        return bytes(self.data[a - BASE : a - BASE + n])

    def put(self, i, v):
        struct.pack_into("<III", self.data, 20 + (i - 1) % 4 * 12, i, i * 8, v)
        struct.pack_into("<I", self.data, 16, i)


def ring():
    return TraceRing(Point(BASE, 68, "struct"), VAR)


def test_overrun():
    d = Memory()
    r = ring()
    for i in range(1, 7):
        d.put(i, i)
    assert [s for s, ms, data in r.drain(d)] == [3, 4, 5, 6]
    assert r.lost == 2
    assert r.drain(d) == []
    d.put(7, 8)
    d.put(8, 9)
    d.put(9, 10)
    assert [s for s, ms, data in r.drain(d)] == [7, 8, 9]


def test_torn():
    d = Memory()
    d.put(1, 3)
    struct.pack_into("<I", d.data, 20, 0)
    assert ring().drain(d) == []


def test_fast_pulse(tmp_path):
    d = Memory()
    for i, v in enumerate([0, 1, 0, 0], 1):
        d.put(i, v)
    c = Capture("pulse", VAR, False)
    c.ring = ring()
    c.config = {"enabled": True, "learn": 24, "rules": {"pulse": {"high": 0}}}
    c.run(d, d.stop, tmp_path, False)
    assert c.count == 4
    assert c.analysis.total == 1
    assert len((c.path / "trace.txt").read_text().splitlines()) == 5


@pytest.mark.skipif(not shutil.which("gcc"), reason="requires gcc")
def test_header(tmp_path):
    output = tmp_path / "test.exe"
    src = b"""#define PROBEVIEW_IMPLEMENTATION
#include "probeview_trace.h"
int main(void){unsigned flag=0; PV_TRACE(flag,1);flag=1;PV_TRACE(flag,2);flag=0;PV_TRACE(flag,3);return !(pv_trace.head==3 && pv_trace.slots[1].value==1 && sizeof(pv_trace)==788);}"""
    subprocess.run(
        [
            "gcc",
            "-std=c99",
            "-Wall",
            "-Werror",
            "-I",
            str(Path.cwd()),
            "-x",
            "c",
            "-",
            "-o",
            str(output),
        ],
        input=src,
        check=True,
    )
    subprocess.run([str(output)], check=True)
