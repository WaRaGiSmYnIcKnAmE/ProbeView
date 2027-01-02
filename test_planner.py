import os
import shutil
import subprocess
from pathlib import Path
from threading import Event

import pytest

from planner import make_sample
from symbols import Point


@pytest.fixture(scope="module")
def planner(tmp_path_factory):
    if not shutil.which("rustc"):
        pytest.skip("Install rustc to test the native planner")
    binary = tmp_path_factory.mktemp("rust") / ("plan.exe" if os.name == "nt" else "plan")
    subprocess.run(["rustc", "--edition", "2021", Path(__file__).with_name("planner.rs"),
                    "-o", binary], check=True)
    return binary


class Device:
    def __init__(self):
        self.reads = []

    def read(self, address, size):
        self.reads.append((address, size))
        return bytes((address + i) % 256 for i in range(size))


def test_batches_and_structs(planner):
    from main import sample
    base = 0x200003f8
    plan = [("", str(i), Point(base + 4*i, 4, "I")) for i in range(4)]
    plan.extend([
        ("", "s", Point(base + 16, 8, "union")),
        ("", "s.a", Point(base + 16, 4, "I")),
        ("", "s.b", Point(base + 20, 2, "H")),
        ("GPIO", "R", Point(base + 24, 4, "I")),
        ("GPIO", "S", Point(base + 28, 4, "I")),
    ])
    polling = make_sample(plan, planner)
    dev = Device()
    actual = polling(dev)
    assert dev.reads == [(base, 8), (base+8, 8), (base+16, 8), (base+24, 4), (base+28, 4)]
    expected = sample(Device(), plan, Event())
    assert [(r[0], *r[2:]) for r in actual] == [(r[0], *r[2:]) for r in expected]


@pytest.mark.parametrize("base,step", [(0x20000001, 4), (0x22000000, 4),
                                        (0x40000000, 4), (0x20000000, 8)])
def test_no_overread(planner, base, step):
    dev = Device()
    make_sample([("", str(i), Point(base+i*step, 4, "I")) for i in range(2)], planner)(dev)
    assert dev.reads == [(base, 4), (base+step, 4)]


def test_reject_bad_counts(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: type("Result", (), {"stdout": "2"}))
    with pytest.raises(ValueError):
        make_sample([("GPIO", str(i), Point(0x20000000+4*i, 4, "I")) for i in range(2)], "")
