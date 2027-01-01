"""Opt-in Cortex-M core snapshot. Run exclusively on the probe thread."""

import json
import struct
from bisect import bisect_left
from datetime import datetime
from pathlib import Path
from time import monotonic

from elftools.elf.elffile import ELFFile

DHCSR, DCRSR, DCRDR = 0xE000EDF0, 0xE000EDF4, 0xE000EDF8
DFSR, CPUID = 0xE000ED30, 0xE000ED00
KEY, HALTED, READY = 0xA05F0000, 1 << 17, 1 << 16
REGISTERS = [f"R{i}" for i in range(13)] + ["SP", "LR", "PC", "xPSR", "MSP", "PSP"]


def _word(dev, addr):
    return struct.unpack("<I", dev.read(addr, 4))[0]


class _ResetDuringHalt(RuntimeError):
    pass


def _wait(dev, mask):
    until = monotonic() + 0.25
    while True:
        state = _word(dev, DHCSR)
        if mask == HALTED and state & (1 << 25):
            raise _ResetDuringHalt("Сброс во время остановки. Проверьте состояние ядра.")
        if state & mask:
            return
        if monotonic() > until:
            raise TimeoutError(
                "Нет подтверждения операции ядра. Проверьте состояние МК."
            )


def _halt(dev):
    initial = _word(dev, DHCSR)
    prior = _word(dev, DFSR) & 31
    if initial & HALTED:
        return None, prior
    if initial & (0x2E | (1 << 19)):
        raise RuntimeError("Нельзя остановить ядро в этом режиме отладки")
    # DFSR is sticky. Save and acknowledge stale status while the core is running.
    if prior:
        dev.write_debug(DFSR, prior)
    if _word(dev, DHCSR) & HALTED:
        raise RuntimeError("Сторонняя остановка ядра")
    resumed = False

    def resume():
        nonlocal resumed
        if resumed:
            return
        state = _word(dev, DHCSR)
        if not state & HALTED:
            resumed = True
            return
        if state & (1 << 25) or _word(dev, DFSR) & 31 != 1:
            raise RuntimeError(
                "Причина остановки изменилась. Ядро оставлено остановленным."
            )
        dev.write_debug(DFSR, 1)
        dev.write_debug(DHCSR, KEY | 1)
        if not initial & 1:
            if _word(dev, DHCSR) & HALTED:
                raise RuntimeError("Повторная остановка ядра. Проверьте отладчик.")
            dev.write_debug(DHCSR, KEY)
        resumed = True

    # A transport error can occur even after the target accepted HALT.
    # Retry only the ownership check, never the halt command.
    try:
        dev.write_debug(DHCSR, KEY | 3)
        _wait(dev, HALTED)
        reason = _word(dev, DFSR) & 31
    except _ResetDuringHalt:
        # S_RESET_ST is cleared on read. A second check would lose this evidence.
        raise
    except Exception:
        try:
            resume()
        except Exception as error:
            raise RuntimeError(
                f"Сбой SWD при остановке. Ядро может оставаться остановленным • {error}"
            ) from error
        raise
    if reason != 1:
        raise RuntimeError("Сторонняя остановка. Ядро оставлено остановленным.")
    return resume, prior


def _collect(dev, cpuid, prior):
    warnings = []
    regs, stacks = {}, {}
    report = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="microseconds"),
        "cpuid": cpuid,
        "registers": regs,
        "stacks": stacks,
        "warnings": warnings,
        "previous_dfsr": prior,
        "locations": {},
    }
    fault = {"DFSR": _word(dev, DFSR), "ICSR": _word(dev, CPUID + 4)}
    if (cpuid >> 4) & 0xFFF in (0xC23, 0xC24, 0xC27):
        for name, offset in (
            ("SHCSR", 36),
            ("CFSR", 40),
            ("HFSR", 44),
            ("MMFAR", 52),
            ("BFAR", 56),
        ):
            fault[name] = _word(dev, CPUID + offset)
    report["fault"] = fault
    # DCRSR with bit 16 clear transfers from CPU to DCRDR.
    for index, name in enumerate(REGISTERS):
        dev.write_debug(DCRSR, index)
        _wait(dev, READY)
        regs[name] = _word(dev, DCRDR)
    if not _word(dev, DHCSR) & HALTED:
        raise RuntimeError("Ядро не остановлено, снимок недостоверен")
    for name in ("MSP", "PSP"):
        addr = regs[name]
        if not 0x20000000 <= addr < 0x40000000 or addr % 4:
            if addr:
                warnings.append(f"{name} вне выровненной области SRAM")
            continue
        if name == "PSP" and addr == regs["MSP"]:
            stacks[name] = stacks["MSP"]
            continue
        words = stacks[name] = []
        # Cortex-M memory AP can wrap a block transfer at a 1 KiB boundary.
        # Avoid accessing outside inferred SRAM when a stack pointer is invalid.
        try:
            size = min(128, 1024 - addr % 1024)
            data = dev.read(addr, size)
            words.extend(struct.unpack(f"<{size // 4}I", data))
        except Exception as exc:  # noqa: BLE001 - drivers raise vendor-specific faults
            warnings.append(f"{name} • ошибка чтения стека • {exc}")
    return report


def resolve(axf, addresses):
    """Match Thumb code addresses to ELF functions and DWARF line ranges."""
    wanted = sorted({x & ~1 for x in addresses})
    found = {}
    if not axf or not wanted:
        return found
    with open(axf, "rb") as f:
        elf = ELFFile(f)
        table = elf.get_section_by_name(".symtab")
        if table:
            for symbol in table.iter_symbols():
                if symbol["st_info"]["type"] != "STT_FUNC":
                    continue
                start = symbol["st_value"] & ~1
                end = start + max(1, symbol["st_size"])
                for address in wanted[
                    bisect_left(wanted, start) : bisect_left(wanted, end)
                ]:
                    found.setdefault(f"0x{address:08x}", {})["function"] = symbol.name
        if elf.has_dwarf_info(strict=True):
            dwarf = elf.get_dwarf_info()
            for cu in dwarf.iter_CUs():
                program = dwarf.line_program_for_CU(cu)
                if program is None:
                    continue
                previous = None
                files = program["file_entry"]
                for entry in program.get_entries():
                    state = entry.state
                    if state is None:
                        continue
                    if previous is not None:
                        index = previous.file - (0 if program["version"] >= 5 else 1)
                        if 0 <= index < len(files):
                            for address in wanted[
                                bisect_left(wanted, previous.address) : bisect_left(
                                    wanted, state.address
                                )
                            ]:
                                found.setdefault(f"0x{address:08x}", {}).update(
                                    file=files[index].name.decode(errors="replace"),
                                    line=previous.line,
                                )
                    previous = None if state.end_sequence else state
    return found


def _save(folder, axf, data):
    registers = data["registers"]
    addresses = [registers["PC"], registers["LR"]]
    addresses.extend(
        word for words in data["stacks"].values() for word in words if word
    )
    try:
        data["locations"] = resolve(axf, addresses)
    except Exception as exc:  # noqa: BLE001 - preserve core data on any invalid DWARF
        data["warnings"].append(f"Ошибка AXF • {exc}")
    lines = [data["timestamp"], "Снимок после обнаружения события"]
    for group in ("registers", "fault"):
        lines.extend(f"{k:<8} 0x{v:08X}" for k, v in data[group].items())
    for name, words in data["stacks"].items():
        lines.append(f"Стек {name}")
        lines.extend(
            f"0x{registers[name] + i * 4:08X}  0x{x:08X}" for i, x in enumerate(words)
        )
    lines.append("Совпадения адресов с кодом. Слова стека могут быть обычными данными.")
    for addr, item in data["locations"].items():
        lines.append(
            f"{addr}  {item.get('function', '')}  {item.get('file', '')} {item.get('line', '')}"
        )
    lines.extend(data["warnings"])
    (folder / "cpu.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (folder / "cpu.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def snapshot(dev, folder: Path, axf: str, hold: bool = False):
    """Return a one-shot release callback only for an explicitly held, owned halt."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    cpuid = _word(dev, CPUID)
    if (cpuid >> 4) & 0xFFF not in (0xC20, 0xC60, 0xC23, 0xC24, 0xC27):
        raise ValueError("Поддерживаются Cortex-M0/M0+/M3/M4/M7")
    release, prior = _halt(dev)
    try:
        data = _collect(dev, cpuid, prior)
        data["already_halted"] = release is None
        if release and not hold:
            resume, release = release, None
            resume()
        _save(folder, axf, data)
    except BaseException:
        if release:
            release()
        raise
    return release
