"""Rejoin a live session without touching the probe or replaying its configuration."""

import json
from pathlib import Path
import psutil

KEY = "night/active"


def identity(pid):
    return [pid, psutil.Process(pid).create_time()]


def running(record):
    try:
        pid, birth = record
        if type(pid) is not int or pid <= 0:
            return False
        proc = psutil.Process(pid)
        return proc.create_time() == birth and proc.status() != psutil.STATUS_ZOMBIE
    except (ValueError, TypeError, OverflowError, psutil.NoSuchProcess):
        return False


def register_worker(root):
    tmp = root / "worker-id.tmp"
    tmp.write_text(json.dumps(identity(psutil.Process().pid)), encoding="ascii")
    tmp.replace(root / "worker-id.json")


class Attached:
    """The watchdog may replace the worker. If the watchdog dies, track the worker."""

    def __init__(self, root, guard):
        self.root, self.guard = root, guard

    def poll(self):
        try:
            if running(self.guard):
                return None
            try:
                worker = json.loads(
                    (self.root / "worker-id.json").read_text(encoding="ascii")
                )
            except (OSError, ValueError):
                return 1
            if running(worker):
                return None
        except psutil.AccessDenied:
            # Leave ownership unresolved rather than opening another connection.
            return None
        return 0 if (self.root / "finished").is_file() else 1


def remember(settings, root, child):
    try:
        guard = identity(child.pid)
    except psutil.NoSuchProcess:
        return
    settings.setValue(KEY, json.dumps([str(root), guard]))
    settings.sync()


def forget(settings, root):
    settings.sync()
    try:
        if json.loads(settings.value(KEY, "null"))[0] == str(root):
            settings.remove(KEY)
            settings.sync()
    except (ValueError, TypeError, IndexError, KeyError):
        pass


def find(settings):
    settings.sync()
    try:
        directory, guard = json.loads(settings.value(KEY, "null"))
        root = Path(directory)
        if not root.is_absolute() or not root.name.startswith("Night_"):
            return None
    except (TypeError, ValueError):
        return None
    handle = Attached(root, guard)
    if handle.poll() is not None:
        forget(settings, root)
        return None
    return root, handle


def start_lock():
    """Serialize simultaneous requests from separate UI instances."""
    from PySide6.QtCore import QLockFile, QStandardPaths

    base = (
        Path(QStandardPaths.writableLocation(QStandardPaths.GenericConfigLocation))
        / "ProbeView"
    )
    base.mkdir(exist_ok=True, parents=True)
    lock = QLockFile(str(base / "night-start.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise OSError("Идёт запуск дежурства в другом окне")
    return lock
