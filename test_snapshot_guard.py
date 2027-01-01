import pytest

import blackbox as bb
import diagnostics
from test_blackbox import Model


@pytest.mark.parametrize("address", [bb.DHCSR, bb.DFSR])
@pytest.mark.parametrize("foreign", [False, True])
def test_transport_error_after_halt(tmp_path, address, foreign):
    dev = Model()
    read = dev.read

    def glitch(addr, size):
        if addr == address and dev.mem[bb.DHCSR] & bb.HALTED:
            dev.read = read
            if foreign:
                dev.mem[bb.DFSR] |= 2
            raise OSError("SWD")
        return read(addr, size)

    dev.read = glitch
    with pytest.raises(RuntimeError if foreign else OSError, match="SWD"):
        bb.snapshot(dev, tmp_path, "", hold=True)
    assert bool(dev.mem[bb.DHCSR] & bb.HALTED) == foreign


def test_report_before_release(tmp_path, monkeypatch):
    dev = Model()
    task = diagnostics.SnapshotTask()

    def check():
        assert task.paused.is_set()
        assert dev.mem[bb.DHCSR] & bb.HALTED
        assert (tmp_path / "exception.txt").stat().st_size

    monkeypatch.setattr(task.release, "wait", check)
    task.run(dev, tmp_path, "", True)
    assert dev.mem[bb.DHCSR] == bb.READY


def test_report_failure_releases_core(tmp_path):
    dev = Model()
    task = diagnostics.SnapshotTask()
    (tmp_path / "exception.txt").mkdir()
    task.release.set()
    with pytest.raises(OSError):
        task.run(dev, tmp_path, "", True)
    assert dev.mem[bb.DHCSR] == bb.READY


def test_reset_during_halt_never_resumes(tmp_path):
    dev = Model()
    read = dev.read

    def reset_once(addr, size):
        if addr == bb.DHCSR and dev.mem[addr] & bb.HALTED:
            dev.read = read
            return (dev.mem[addr] | (1 << 25)).to_bytes(size, "little")
        return read(addr, size)

    dev.read = reset_once
    with pytest.raises(RuntimeError, match="Сброс"):
        bb.snapshot(dev, tmp_path, "")
    assert dev.mem[bb.DHCSR] & bb.HALTED
