"""Read-only session tools shared by live plots, replay and diagnostics."""

from rotation import lines
from contextlib import closing
from collections import deque
from datetime import datetime
import math
from pathlib import Path
from threading import Lock
from time import monotonic

from analysis_engine import channel, number


class Live:
    """Immutable samples after publication. Empty frames mark discontinuities."""

    def __init__(self):
        self._data = deque(maxlen=10000)
        self._lock = Lock()

    def clear(self):
        with self._lock:
            self._data.clear()

    def samples(self):
        with self._lock:
            return list(self._data)

    def publish(self, rows, now=None):
        values = {}
        for g, _, name, _, text, _ in rows:
            try:
                value = number(text)
            except ValueError:
                continue
            if math.isfinite(value):
                values[channel(g, name)] = value
        if now is None:
            now = monotonic()
        with self._lock:
            if self._data and self._data[-1][0] > now:
                self._data.clear()
            self._data.append((now, values))


def records(path):
    """Stream (absolute seconds, full channel name, numeric value) in file order."""
    path = Path(path)
    group = path.stem.removeprefix("reg_") if path.stem.startswith("reg_") else ""
    with closing(lines(path)) as f:
        for line in f:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) != 5:
                continue
            stamp, name, _, value, _ = parts
            try:
                v = number(value)
                t = datetime.fromisoformat(stamp).timestamp()
                if math.isfinite(v):
                    yield t, channel(group, name), v
            except (ValueError, OSError, OverflowError):
                continue


def files(folder):
    folder = Path(folder)
    return [
        p
        for p in (folder / "variables.txt", *sorted(folder.glob("reg_*.txt")))
        if p.is_file()
    ]


def gaps(folder):
    path = Path(folder) / "anomalies.txt"
    if not path.is_file():
        return []
    result = []
    with closing(lines(path)) as f:
        for line in f:
            fields = line.split("\t")
            if len(fields) >= 3 and fields[2] == "Разрыв связи":
                try:
                    result.append(datetime.fromisoformat(fields[0]).timestamp())
                except (ValueError, OSError, OverflowError):
                    pass
    return result
