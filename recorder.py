import re
from contextlib import ExitStack
from datetime import datetime
from itertools import count

from disk_guard import DiskGuard
from rotation import Compressor, RotatingStream, RotationPolicy


class Recorder:
    def __init__(
        self, base, groups, demo=False, config=None, *, rotation=RotationPolicy()
    ):
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f") + (
            "_demo" if demo else ""
        )
        for i in count():
            self.path = base / (stamp if not i else f"{stamp}_{i}")
            try:
                self.path.mkdir(parents=True)
                break
            except FileExistsError:
                continue
        self.guard = DiskGuard(self.path, config)
        self.files = {}
        with ExitStack() as stack:
            self.rotation = rotation
            self.pool = stack.enter_context(Compressor(self.guard))
            for group in groups:
                stem = (
                    "variables"
                    if not group
                    else "reg_" + re.sub(r"[^\w.-]", "_", group)[:60]
                )
                for i in count():
                    file = self.path / (stem + (f"_{i}" if i else "") + ".txt")
                    try:
                        stream = stack.enter_context(self.stream(file.name))
                        break
                    except FileExistsError:
                        continue
                stream.write("time\tname\taddress\tvalue\thex\n")
                self.files[group] = stream
            self.coverage = None
            if config and config.get("coverage"):
                from event_count import EventCount

                self.coverage = EventCount(**config["coverage"])
                stack.callback(self.save_coverage)
            self.analysis = None
            if config and config["enabled"]:
                from analysis_engine import Analysis

                stream = stack.enter_context(self.stream("anomalies.txt"))
                self.analysis = Analysis(self.path, config, stream)
                self.analysis.coverage = self.coverage
                stack.callback(self.analysis.close)
            self.stack = stack.pop_all()

    def stream(self, name):
        return RotatingStream(
            self.path / name, self.pool, self.rotation, name != "events.txt"
        )

    def write(self, rows, now=None):
        for group, stamp, name, address, value, raw in rows:
            self.files[group].write(f"{stamp}\t{name}\t{address}\t{value}\t{raw}\n")

        if self.coverage:
            self.coverage.feed(rows)
        if self.analysis:
            self.analysis.feed(rows, now)

    @property
    def coverage_status(self):
        return " • " + self.coverage.brief() if self.coverage else ""

    def save_coverage(self):
        (self.path / "coverage.txt").write_text(
            self.coverage.report() + "\n", encoding="utf-8"
        )

    def close(self):
        self.stack.close()
