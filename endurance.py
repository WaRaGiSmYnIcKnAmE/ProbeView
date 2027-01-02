"""Reproducible endurance scenario without a physical probe. See docs/ENDURANCE.md."""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import time

import psutil

from main import reconnect
from recorder import Recorder
from sessions import Live, files, records
from symbols import Point


class IntermittentProbe:
    """One unavailable wake, then one failed reattach before success."""

    def __init__(self):
        self.online = True
        self.attempts = self.recoveries = 0

    def close(self):
        self.online = False

    def open(self, reset):
        if reset:
            raise RuntimeError("Unexpected reset")
        self.attempts += 1
        if self.attempts % 2:
            raise OSError("USB unavailable")
        self.online = True
        self.recoveries += 1

    def read(self, index):
        if not self.online or index % 5400 == 5100:
            raise OSError("Simulated disconnect")
        return (index + 100 * (index // 450)).to_bytes(4, "little")


class Stop:
    def __init__(self, realtime):
        self.realtime = realtime
        self.waits = 0

    def is_set(self):
        return False

    def wait(self, delay):
        self.waits += 1
        if self.waits > 2:
            raise RuntimeError("Reconnection exceeded retry budget")
        if self.realtime:
            time.sleep(delay)
        return False


def run(base, hours, realtime=False):
    probe, live = IntermittentProbe(), Live()
    process = psutil.Process()
    point = Point(0x20000000, 4, "I")
    config = dict(enabled=True, learn=24, rules={"wake": {"step": 10}})
    log = Recorder(base, ["", "GPIOA"], demo=True, config=config)
    engine = log.analysis
    started, wall = engine.start, datetime.now().astimezone()
    now = started
    engine.clock = lambda: now
    engine.stamp = lambda: (wall + timedelta(seconds=now - started)).isoformat(
        timespec="milliseconds"
    )
    rss, max_history, late = [], 0, 0
    frames = hours * 450
    try:
        for index in range(1, frames + 1):
            scheduled = started + index * 8
            if realtime:
                time.sleep(max(0, scheduled - time.monotonic()))
            now = time.monotonic() if realtime else scheduled
            late += int(now - scheduled >= 8)
            try:
                data = probe.read(index)
            except OSError as error:
                engine.gap(str(error))
                live.publish([], now)
                reconnect(probe, Stop(realtime))
                continue

            stamp = engine.stamp()
            rows = [
                point.row("wake", data, stamp),
                point.row("state", (index % 3).to_bytes(4, "little"), stamp),
                point.row("count", index.to_bytes(4, "little"), stamp),
                point.row("IDR", (index % 2).to_bytes(4, "little"), stamp, "GPIOA"),
            ]
            live.publish(rows, now)
            log.write(rows, now)
            max_history = max(max_history, len(engine.history))
            if index % 450 == 0:
                rss.append(process.memory_info().rss)
    finally:
        log.close()

    rows_saved = sum(1 for path in files(log.path) for _ in records(path))
    metrics = dict(
        hours=hours,
        realtime=realtime,
        elapsed=time.monotonic() - started,
        expected=frames,
        received=engine.samples,
        rows_saved=rows_saved,
        late_by_full_period=late,
        disconnects=engine.gaps,
        attempts=probe.attempts,
        recoveries=probe.recoveries,
        detected_steps=engine.counts["wake", "Скачок"],
        max_history=max_history,
        live_frames=len(live.samples()),
        rss_hourly_bytes=rss,
    )
    (log.path / "endurance.json").write_text(json.dumps(metrics, indent=2))
    return metrics


def validate(m):
    hours = m["hours"]
    gaps = hours // 12
    expected = dict(
        received=hours * 450 - gaps,
        rows_saved=4 * (hours * 450 - gaps),
        late_by_full_period=0,
        disconnects=gaps,
        attempts=gaps * 2,
        recoveries=gaps,
        detected_steps=hours,
        max_history=20000,
        live_frames=min(10000, hours * 450),
    )
    for key, value in expected.items():
        if m[key] != value:
            raise RuntimeError(f"{key}: {m[key]} != {value}")
    # Discard initial cache warmup. This threshold catches gross growth only.
    settled = m["rss_hourly_bytes"][min(23, hours // 2):]
    if max(settled) - settled[0] > 64 * 1024**2:
        raise RuntimeError("RSS grew by more than 64 MiB after warmup")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=int, choices=(12, 24, 72), default=12)
    parser.add_argument("--realtime", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("endurance-logs"))
    args = parser.parse_args()
    report = run(args.output, args.hours, args.realtime)
    print(json.dumps(report, indent=2))
    validate(report)
