import json
import shutil
import subprocess
import sys

import pytest

import blackbox as bb


class Model:
    def __init__(self):
        self.mem = {bb.CPUID: 0x410CC601, bb.DHCSR: bb.READY, bb.DFSR: 0}
        self.reg = {13: 0x20000008, 14: 0x08000041, 15: 0x08001000, 17: 0x20000008}
        self.writes = []

    def read(self, addr, size):
        if 0x20000000 <= addr < 0x20001000:
            return bytes(range(size))
        return self.mem.get(addr, 0).to_bytes(size, "little")

    def write_debug(self, addr, value):
        self.writes.append((addr, value))
        if addr == bb.DHCSR:
            self.mem[addr] = bb.READY | (value & 3)
            if value & 2:
                self.mem[addr] |= bb.HALTED
                self.mem[bb.DFSR] = 1
        elif addr == bb.DFSR:
            self.mem[addr] &= ~value
        elif addr == bb.DCRSR:
            self.mem[bb.DCRDR] = self.reg.get(value, 0)
        else:
            raise AssertionError(addr)


def test_running_and_stack(tmp_path):
    dev = Model()
    assert bb.snapshot(dev, tmp_path, "") is None
    data = json.loads((tmp_path / "cpu.json").read_text(encoding="utf-8"))
    assert not data["already_halted"]
    assert data["registers"]["PC"] == 0x08001000
    assert data["stacks"]["MSP"][1] == 0x07060504
    assert "CFSR" not in data["fault"]
    assert dev.mem[bb.DHCSR] == bb.READY


def test_preexisting_halt(tmp_path):
    dev = Model()
    dev.mem[bb.DHCSR] |= bb.HALTED | 3
    dev.mem[bb.DFSR] = 2
    assert bb.snapshot(dev, tmp_path, "", hold=True) is None
    assert all(addr == bb.DCRSR for addr, _ in dev.writes)
    assert dev.mem[bb.DHCSR] & bb.HALTED


def test_error_cleanup(monkeypatch, tmp_path):
    dev = Model()

    def fail(*args):
        raise OSError("failure")

    monkeypatch.setattr(bb, "_save", fail)
    with pytest.raises(IOError):
        bb.snapshot(dev, tmp_path, "", hold=True)
    assert dev.mem[bb.DHCSR] == bb.READY


def test_hold_and_idempotent_resume(tmp_path):
    dev = Model()
    dev.mem[bb.CPUID] = 0x410FC241
    dev.mem[bb.DHCSR] |= 1
    resume = bb.snapshot(dev, tmp_path, "", hold=True)
    assert dev.mem[bb.DHCSR] & bb.HALTED
    assert (
        "HFSR"
        in json.loads((tmp_path / "cpu.json").read_text(encoding="utf-8"))["fault"]
    )
    resume()
    assert dev.mem[bb.DHCSR] == bb.READY | 1
    n = len(dev.writes)
    resume()
    assert n == len(dev.writes)


def test_foreign_stop(tmp_path):
    dev = Model()
    resume = bb.snapshot(dev, tmp_path, "", hold=True)
    dev.mem[bb.DFSR] |= 2
    with pytest.raises(RuntimeError):
        resume()
    assert dev.mem[bb.DHCSR] & bb.HALTED


@pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("gcc"), reason="Linux ELF"
)
def test_resolve(tmp_path):
    exe = tmp_path / "test.elf"
    source = tmp_path / "program.c"
    source.write_text("int main(void){return 0;}")
    subprocess.run(
        ["gcc", "-gdwarf-4", "-falign-functions=8", str(source), "-o", str(exe)],
        check=True,
    )
    with exe.open("rb") as f:
        addr = (
            bb.ELFFile(f)
            .get_section_by_name(".symtab")
            .get_symbol_by_name("main")[0]["st_value"]
        )
    assert bb.resolve(exe, [addr | 1])[f"0x{addr:08x}"] == {
        "function": "main",
        "file": "program.c",
        "line": 1,
    }
