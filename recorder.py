import re
from contextlib import ExitStack
from datetime import datetime
from itertools import count


class Recorder:
    def __init__(self, base, groups, demo=False, config=None):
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
        self.files = {}
        with ExitStack() as stack:
            for group in groups:
                stem = (
                    "variables"
                    if not group
                    else "reg_" + re.sub(r"[^\w.-]", "_", group)[:60]
                )
                for i in count():
                    file = self.path / (stem + (f"_{i}" if i else "") + ".txt")
                    try:
                        stream = stack.enter_context(
                            file.open("x", encoding="utf-8", buffering=1)
                        )
                        break
                    except FileExistsError:
                        continue
                stream.write("time\tname\taddress\tvalue\thex\n")
                self.files[group] = stream
            self.analysis = None
            if config and config["enabled"]:
                from analysis_engine import Analysis

                stream = stack.enter_context(
                    (self.path / "anomalies.txt").open(
                        "x", encoding="utf-8", buffering=1
                    )
                )
                self.analysis = Analysis(self.path, config, stream)
                stack.callback(self.analysis.close)
            self.stack = stack.pop_all()

    def write(self, rows, now=None):
        for group, stamp, name, address, value, raw in rows:
            self.files[group].write(f"{stamp}\t{name}\t{address}\t{value}\t{raw}\n")

        if self.analysis:
            self.analysis.feed(rows, now)

    def close(self):
        self.stack.close()
