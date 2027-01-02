"""Process boundary for non-halting overnight acquisition."""

import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import time
from threading import Event

from recorder import Recorder
from symbols import Point
from health import Health


def binary(name):
    exe = name + (".exe" if os.name == "nt" else "")
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / exe
    root = Path(__file__).resolve().parent
    target = root / "build" / exe
    target.parent.mkdir(exist_ok=True)
    source = root / (name + ".rs")
    if not target.exists() or source.stat().st_mtime > target.stat().st_mtime:
        subprocess.run(
            ["rustc", "--edition=2021", "-O", source, "-o", target], check=True
        )
    return target


def launch(base, plan, demo, adapter, config):
    guard = binary("watchdog")
    if not demo:
        binary("planner")
    path = Path(base).resolve() / datetime.now().strftime("Night_%Y-%m-%d_%H-%M-%S_%f")
    path.mkdir(parents=True)
    data = dict(
        plan=[(g, n, asdict(p)) for g, n, p in plan],
        demo=demo,
        adapter=adapter,
        config=config,
    )
    (path / "night.json").write_text(json.dumps(data), encoding="utf-8")
    args = [guard, sys.executable]
    if not getattr(sys, "frozen", False):
        args.append(Path(__file__).resolve().with_name("main.py"))
    with (path / "worker.txt").open("a") as out:
        child = subprocess.Popen(
            [*args, "--night-worker", path],
            cwd=path,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return path, child


def beat(root, message, rows=()):
    temp = root / "heartbeat.tmp"
    temp.write_text(json.dumps([time.time_ns(), message, rows]), encoding="utf-8")
    for retry in range(5):
        try:
            temp.replace(root / "heartbeat")
            return
        except PermissionError:
            time.sleep(0.02)
    raise OSError("Не удалось обновить состояние записи")


def worker(root, Demo, sample):
    import adapters
    from probe import Probe, PROFILES

    data = json.loads((root / "night.json").read_text(encoding="utf-8"))
    demo, key = data["demo"], data["adapter"]
    plan = [(g, n, Point(**p)) for g, n, p in data["plan"]]
    dev = Demo() if demo else Probe(key) if key in PROFILES else adapters.create(key)
    serial = root / "serial.txt"
    if isinstance(dev, Probe) and serial.exists():
        dev.serial = serial.read_text(encoding="utf-8")
    if demo:
        event = Event()
        read = lambda: sample(dev, plan, event)
    else:
        from planner import make_sample

        acquire = make_sample(plan, binary("planner"))
        read = lambda: acquire(dev)
    log = Recorder(root, sorted({g for g, _, _ in plan}), demo, data["config"])
    health = Health(log.path)
    online = False
    count = 0
    due = 0
    try:
        health.start()
        while not (root / "STOP").exists():
            log.guard.check()
            try:
                if not online:
                    dev.open(False)
                    online = True
                    if isinstance(dev, Probe) and dev.serial and not serial.exists():
                        serial.write_text(dev.serial, encoding="utf-8")
                rows = read()
            except Exception as error:
                if online or not log.analysis.gaps:
                    log.analysis.gap(str(error))
                online = False
                beat(root, f"Повтор без сброса • {error} • {health.tick()}")
                dev.close()
                time.sleep(0.5)
                continue
            log.write(rows)
            count += 1
            if time.monotonic() >= due:
                beat(
                    root,
                    f"{count} кадров • Аномалии {log.analysis.total}{log.coverage_status} • {health.tick()}",
                    rows,
                )
                due = time.monotonic() + 1
            if demo:
                time.sleep(0.01)
    finally:
        try:
            dev.close()
        finally:
            try:
                log.close()
            finally:
                health.close()
    beat(root, f"Запись завершена • {log.path}")


def run(root, Demo, sample):
    try:
        from recovery import register_worker

        register_worker(root)
        worker(root, Demo, sample)
        (root / "finished").touch()
    except Exception as error:
        import traceback

        from contextlib import suppress

        # A full volume may also reject diagnostics. Tell the watchdog not to retry.
        with suppress(OSError):
            (root / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        with suppress(OSError):
            beat(root, f"Ошибка ночной записи • {error}")
        return 42
    return 0
