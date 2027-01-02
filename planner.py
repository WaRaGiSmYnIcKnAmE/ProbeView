"""Plan consecutive Cortex-M SRAM word transfers once per recording."""

from datetime import datetime
import subprocess

from symbols import read_point


def make_sample(plan, binary):
    # Group fields with their enclosing aggregate before passing read requests
    # to the planner. Names and values never cross the process boundary.
    roots = []
    for group, name, point in plan:
        if not group and roots:
            _, parent, obj, fields = roots[-1]
            if obj.aggregate and name.startswith(parent + "."):
                fields.append((group, name, point))
                continue
        roots.append((group, name, point, [(group, name, point)]))

    requests = "".join(
        f"{p.address} {p.size} {int(not g and not p.aggregate)}\n"
        for g, _, p, _ in roots
    )
    result = subprocess.run(
        [str(binary)], input=requests, text=True, capture_output=True,
        check=True, timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    batches = []
    index = 0
    for line in result.stdout.splitlines():
        count = int(line)
        if count < 1 or index + count > len(roots):
            raise ValueError("Повреждён план чтения SWD")
        batch = roots[index:index + count]
        start = batch[0][2].address
        # Independently validate the untrusted counts before any hardware I/O.
        if count > 1 and (
            not 0x20000000 <= start < 0x22000000 or start % 4
            or start % 1024 + 4 * count > 1024
            or any(
                group or point.aggregate or point.address != start + i * 4 or point.size != 4
                for i, (group, _, point, _) in enumerate(batch)
            )
        ):
            raise ValueError("Недопустимый диапазон чтения SWD")
        batches.append((start, count, batch[0][2], [f for *_, fields in batch for f in fields]))
        index += count
    if index != len(roots):
        raise ValueError("Неполный план чтения SWD")

    def sample(dev):
        rows = []
        for address, count, first, fields in batches:
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            if count == 1:
                data = read_point(dev, first)
                if len(data) != first.size:
                    raise IOError("Неполное чтение объекта")
            else:
                data = dev.read(address, 4 * count)
                if len(data) != 4 * count:
                    raise IOError("Неполное чтение RAM")
            for group, name, point in fields:
                offset = point.address - address
                rows.append(point.row(name, data[offset:offset + point.size], stamp, group))
        return rows

    return sample
