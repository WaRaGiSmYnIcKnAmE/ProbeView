"""Read static watch expressions and CMSIS-SVD register descriptions."""

import struct
from dataclasses import dataclass
from defusedxml.ElementTree import parse
from elftools.elf.elffile import ELFFile


@dataclass(frozen=True)
class Point:
    address: int
    size: int
    fmt: str
    shift: int = 0
    bits: int = 0

    def extract(self, data):
        if not self.bits:
            return data
        return (int.from_bytes(data, "little") >> self.shift) & ((1 << self.bits) - 1)

    @property
    def aggregate(self):
        return self.fmt in ("struct", "union")

    def row(self, name, data, stamp, group=""):
        if len(data) != self.size:
            raise IOError(f"Неполное чтение {name}")
        if self.bits:
            number = self.extract(data)
            data = number.to_bytes((self.bits + 7) // 8, "little")
            if self.fmt == "signed" and number & (1 << (self.bits - 1)):
                number -= 1 << self.bits
            value = str(number)
        elif self.aggregate:
            value = f"{self.fmt} • {self.size} Б"
        else:
            number = struct.unpack("<" + self.fmt, data)[0]
            value = format(number, ".7g") if self.fmt == "f" else str(number)
        return (
            group,
            stamp,
            name,
            f"0x{self.address:08X}",
            value,
            "0x" + data[::-1].hex().upper(),
        )


def descendants(points, key):
    return {n: p for n, p in points.items() if n.startswith(key + ".")}


def read_point(device, point):
    if not point.aggregate:
        return device.read(point.address, point.size)
    # Split long reads at the MEM-AP auto-increment boundary.
    data = bytearray()
    while len(data) < point.size:
        address = point.address + len(data)
        size = min(1024 - address % 1024, point.size - len(data))
        part = device.read(address, size)
        if len(part) != size:
            raise IOError("Неполное чтение объекта")
        data.extend(part)
    return bytes(data)


_UNSIGNED = {1: "B", 2: "H", 4: "I", 8: "Q"}


def _attr(die, key, default=None):
    value = die.attributes.get("DW_AT_" + key)
    return default if value is None else value.value


def _type(die):
    for _ in range(32):
        if "DW_AT_type" not in die.attributes:
            return None
        die = die.get_DIE_from_attribute("DW_AT_type")
        if die.tag not in (
            "DW_TAG_const_type",
            "DW_TAG_typedef",
            "DW_TAG_volatile_type",
            "DW_TAG_restrict_type",
        ):
            return die


def _member_offset(value):
    # Older ARM compilers emit DW_OP_plus_uconst instead of a constant.
    if isinstance(value, int):
        return value
    if value and value[0] == 0x23 and 2 <= len(value) <= 6:
        total = 0
        for i, byte in enumerate(value[1:]):
            total |= (byte & 127) << (7 * i)
            if byte < 128:
                return total if i + 2 == len(value) else None
    return None


def _expand(points, name, addr, typ, depth=0):
    if typ is None or depth > 8 or len(points) >= 100000:
        return
    if typ.tag in ("DW_TAG_structure_type", "DW_TAG_union_type"):
        size = _attr(typ, "byte_size")
        if isinstance(size, int) and 0 < size <= 65536:
            points[name] = Point(
                addr, size, "union" if typ.tag == "DW_TAG_union_type" else "struct"
            )
        for member in typ.iter_children():
            if member.tag != "DW_TAG_member":
                continue
            field = _attr(member, "name")
            offset = _member_offset(_attr(member, "data_member_location", 0))
            bits = _attr(member, "bit_size")
            if bits is not None:
                base = _type(member)
                if (
                    not field
                    or not base
                    or not isinstance(bits, int)
                    or not 1 <= bits <= 64
                ):
                    continue
                position = _attr(member, "data_bit_offset")
                if position is None:
                    storage = _attr(member, "byte_size", _attr(base, "byte_size"))
                    msb = _attr(member, "bit_offset")
                    if not all(isinstance(x, int) for x in (offset, storage, msb)):
                        continue
                    position = 8 * (offset + storage) - msb - bits
                if (
                    isinstance(position, int)
                    and isinstance(size, int)
                    and 0 <= position <= 8 * size - bits
                ):
                    byte, shift = divmod(position, 8)
                    fmt = "signed" if _attr(base, "encoding") in (5, 6) else "unsigned"
                    points[name + "." + field.decode(errors="replace")] = Point(
                        addr + byte, (bits + shift + 7) // 8, fmt, shift, bits
                    )
                continue
            if not field and isinstance(offset, int):
                nested = _type(member)
                if nested and nested.tag in (
                    "DW_TAG_structure_type",
                    "DW_TAG_union_type",
                ):
                    outer = points.get(name)
                    _expand(points, name, addr + offset, nested, depth + 1)
                    if outer:
                        points[name] = outer
                    else:
                        points.pop(name, None)
            elif field and isinstance(offset, int):
                _expand(
                    points,
                    name + "." + field.decode(errors="replace"),
                    addr + offset,
                    _type(member),
                    depth + 1,
                )
        return
    if typ.tag == "DW_TAG_array_type":
        element = _type(typ)
        stride = _attr(element, "byte_size") if element else None
        limits = [d for d in typ.iter_children() if d.tag == "DW_TAG_subrange_type"]
        if stride and len(limits) == 1:
            count = _attr(limits[0], "count")
            if count is None:
                upper = _attr(limits[0], "upper_bound")
                count = upper + 1 if isinstance(upper, int) else 0
            if isinstance(count, int):
                for i in range(min(count, 256)):
                    _expand(
                        points, f"{name}[{i}]", addr + i * stride, element, depth + 1
                    )
        return
    size = _attr(typ, "byte_size", 4 if typ.tag == "DW_TAG_pointer_type" else None)
    if size in _UNSIGNED:
        fmt = _UNSIGNED[size]
        encoding = _attr(typ, "encoding")
        if encoding in (5, 6):
            fmt = fmt.lower()
        elif encoding == 4:
            fmt = {4: "f", 8: "d"}.get(size, fmt)
        points[name] = Point(addr, size, fmt)


def load_symbols(path: str) -> dict[str, Point]:
    """Static objects only. Never infer a live address from a stack location."""
    points = {}
    ambiguous = set()
    objects = {}
    with open(path, "rb") as stream:
        elf = ELFFile(stream)
        if not elf.little_endian or elf.elfclass != 32 or elf["e_type"] != "ET_EXEC":
            raise ValueError("Нужен связанный 32-битный little-endian AXF/ELF")
        table = elf.get_section_by_name(".symtab")
        if table:
            for sym in table.iter_symbols():
                if (
                    sym["st_info"]["type"] != "STT_OBJECT"
                    or not sym.name
                    or sym["st_shndx"] == "SHN_UNDEF"
                ):
                    continue
                addr = sym["st_value"]
                if sym.name in objects and objects[sym.name][0] != addr:
                    ambiguous.add(sym.name)
                objects[sym.name] = (addr, sym["st_size"])
        typed = set()
        if elf.has_dwarf_info(strict=True):
            dwarf = elf.get_dwarf_info()
            for cu in dwarf.iter_CUs():
                for die in cu.iter_DIEs():
                    if die.tag != "DW_TAG_variable":
                        continue
                    loc = _attr(die, "location")
                    label = _attr(die, "name")
                    if not label or not isinstance(loc, (bytes, list)):
                        continue
                    # Single DW_OP_addr, with no stack/register dependencies.
                    if len(loc) != 5 or loc[0] != 3:
                        continue
                    addr = int.from_bytes(loc[1:], "little")
                    name = label.decode(errors="replace")
                    if name in objects and objects[name][0] != addr:
                        ambiguous.add(name)
                    objects.setdefault(name, (addr, 0))
                    typ = _type(die)
                    if typ is not None:
                        typed.add(name)
                        _expand(points, name, addr, typ)
        for name, (addr, size) in objects.items():
            if size in _UNSIGNED and name not in typed:
                points[name] = Point(addr, size, _UNSIGNED[size])
    result = {
        k: v
        for k, v in points.items()
        if k.split(".")[0].split("[")[0] not in ambiguous
    }
    if not result:
        raise ValueError(
            "Нет адресуемых переменных. Включите Debug Information в Keil."
        )
    return result


def _number(value):
    value = value.strip()
    return int(value, 10 if value.isdecimal() else 0)


def _instances(node, name):
    count = _number(node.findtext("dim", "1"))
    step = _number(node.findtext("dimIncrement", "0"))
    labels = node.findtext("dimIndex", "").strip()
    if count > 4096:
        raise ValueError("Слишком большой массив в SVD")
    if not labels:
        indices = range(count)
    elif "-" in labels:
        start, end = labels.split("-", 1)
        if start.isdecimal() and end.isdecimal():
            indices = range(int(start), int(end) + 1)
        elif len(start) == len(end) == 1:
            indices = map(chr, range(ord(start), ord(end) + 1))
        else:
            return
    else:
        indices = labels.split(",")
    for i, index in zip(range(count), indices):
        yield name.replace("%s", str(index)), step * i


def _registers(parent, base, size, access, prefix, out):
    for reg in parent:
        if reg.tag not in ("register", "cluster") or reg.get("derivedFrom"):
            continue  # Unresolved inheritance may hide read side effects.
        width = _number(reg.findtext("size", str(size)))
        mode = reg.findtext("access", access).strip()
        offset = _number(reg.findtext("addressOffset"))
        for name, delta in _instances(reg, reg.findtext("name")):
            addr = base + offset + delta
            if reg.tag == "cluster":
                _registers(reg, addr, width, mode, prefix + name + ".", out)
                continue
            if width not in (8, 16, 32) or addr % (width // 8):
                continue
            if mode not in ("read-only", "read-write", "read-writeOnce"):
                continue
            if reg.find(".//readAction") is not None or any(
                n.text and n.text.strip() in ("write-only", "writeOnce")
                for n in reg.iter("access")
            ):
                continue
            out[prefix + name] = Point(addr, width // 8, _UNSIGNED[width // 8])


def load_svd(path: str) -> dict[str, dict[str, Point]]:
    root = parse(path).getroot()
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    devices = {p.findtext("name"): p for p in root.findall("peripherals/peripheral")}
    result = {}
    for key, peripheral in devices.items():
        chain = [peripheral]
        while chain[-1].get("derivedFrom"):
            ancestor = devices.get(chain[-1].get("derivedFrom"))
            if ancestor is None or ancestor in chain:
                raise ValueError(f"Некорректное наследование SVD у {key}")
            chain.append(ancestor)
        width = _number(root.findtext("size", root.findtext("width", "32")))
        mode = root.findtext("access", "read-write")
        for item in reversed(chain):
            width = _number(item.findtext("size", str(width)))
            mode = item.findtext("access", mode)
        for name, step in _instances(peripheral, key):
            base = _number(peripheral.findtext("baseAddress")) + step
            registers = {}
            for item in chain:
                block = item.find("registers")
                if block is not None:
                    _registers(block, base, width, mode, "", registers)
                    break
            if registers:
                result[name] = registers
    if not result:
        raise ValueError("В SVD нет доступных для чтения регистров")
    return result
