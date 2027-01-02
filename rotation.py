"""Rotate complete UTF-8 lines and stream older chunks in chronological order."""

import gzip
import logging
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore
from typing import Callable


@dataclass(frozen=True)
class RotationPolicy:
    max_bytes: int = 100_000_000
    seconds: float = 3600
    clock: Callable[[], float] = time.monotonic


def _compress(path, reserve):
    tmp = path.with_name(path.name + ".tmp")
    try:
        # Skip optional compression if its temporary output could eat the reserve.
        if (
            shutil.disk_usage(path.parent).free
            <= reserve + 2 * path.stat().st_size + 65536
        ):
            return
        with path.open("rb") as src, gzip.open(tmp, "xb", compresslevel=3) as dst:
            shutil.copyfileobj(src, dst, length=256 * 1024)
        tmp.replace(path.with_name(path.name + ".gz"))
        path.unlink()
    except OSError:
        # The uncompressed file is authoritative until gzip closes successfully.
        logging.exception("Не удалось сжать журнал %s", path)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class Compressor(AbstractContextManager):
    def __init__(self, guard=None):
        self.guard = guard
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gzip")
        self.slots = BoundedSemaphore(64)

    def archive(self, path):
        # Prefer an uncompressed log over stalling acquisition on a slow disk.
        if self.slots.acquire(blocking=False):
            self.worker.submit(
                _compress, path, self.guard.reserve if self.guard else 0
            ).add_done_callback(lambda _: self.slots.release())
        else:
            logging.warning("Очередь сжатия заполнена. Сохранено без сжатия %s", path)

    def __exit__(self, *exc):
        self.worker.shutdown()


class RotatingStream(AbstractContextManager):
    def __init__(self, path, pool, policy, has_header=True):
        self.path = path
        self.pool = pool
        self.policy = policy
        self.header = None if has_header else b""
        self.part = self.size = 0
        self.started = policy.clock()
        self.file = path.open("xb", buffering=0)

    def __exit__(self, *exc):
        self.file.close()

    def _emit(self, data):
        if self.file.write(data) != len(data):
            raise OSError("Неполная запись журнала " + str(self.path))
        self.size += len(data)

    def write(self, text):
        data = text.encode("utf-8")
        if self.pool.guard:
            self.pool.guard.check(len(data))
        if self.header is None:
            self.header = data
        elif self.size > len(self.header) and (
            self.size + len(data) > self.policy.max_bytes
            or self.policy.clock() - self.started >= self.policy.seconds
        ):
            self._rotate()
        self._emit(data)
        return len(text)

    def _rotate(self):
        parts = self.path.parent / "parts"
        parts.mkdir(exist_ok=True)
        dest = parts / f"{self.path.name}.{self.part + 1:08d}"
        self.file.close()
        try:
            self.path.rename(dest)
        except PermissionError:
            # On Windows an open reader can temporarily prevent renaming.
            self.file = self.path.open("ab", buffering=0)
            return
        try:
            self.file = self.path.open("xb", buffering=0)
        except OSError:
            if not self.path.exists():
                dest.rename(self.path)
            raise
        self.size = 0
        self.part += 1
        self.started = self.policy.clock()
        if self.header:
            self._emit(self.header)
        self.pool.archive(dest)


def lines(path):
    """Read closed sessions, including raw parts after an interrupted compression."""
    path = Path(path)
    folder = path.parent / "parts"
    ids = set()
    if folder.is_dir():
        prefix = path.name + "."
        for item in folder.iterdir():
            if item.name.startswith(prefix):
                suffix = item.name[len(prefix) :].removesuffix(".gz")
                if suffix.isdecimal():
                    ids.add(int(suffix))
    for expected, index in enumerate(sorted(ids), 1):
        if expected != index:
            raise OSError(f"Пропущена часть {expected} журнала {path.name}")
        raw = folder / f"{path.name}.{index:08d}"
        try:
            stream = raw.open(encoding="utf-8-sig", errors="replace")
        except FileNotFoundError:
            stream = gzip.open(
                str(raw) + ".gz", "rt", encoding="utf-8-sig", errors="replace"
            )
        with stream:
            if index != 1 and path.name != "events.txt":
                next(stream, None)
            yield from stream
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        if ids and path.name != "events.txt":
            next(stream, None)
        yield from stream
