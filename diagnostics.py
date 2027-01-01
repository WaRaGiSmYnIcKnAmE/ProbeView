from threading import Event
import json
from blackbox import snapshot
from fault import describe


class SnapshotTask:
    """All probe access including resume stays on the acquisition worker."""

    def __init__(self):
        self.paused = Event()
        self.release = Event()

    def run(self, dev, directory, axf, hold):
        resume = snapshot(dev, directory, axf, hold)
        try:
            data = json.loads((directory / "cpu.json").read_text(encoding="utf-8"))
            (directory / "exception.txt").write_text(describe(data), encoding="utf-8")
            if resume:
                self.paused.set()
                self.release.wait()
        finally:
            if resume:
                self.paused.clear()
                resume()
        return directory
