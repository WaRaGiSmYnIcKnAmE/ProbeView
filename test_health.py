from types import SimpleNamespace
from unittest.mock import Mock

import health


def test_sustained_growth_and_disk(tmp_path, monkeypatch):
    process = Mock()
    process.cpu_percent.return_value = 10
    monitor = health.Health(tmp_path)
    monitor.process = process
    monitor.guard = Mock()
    monkeypatch.setattr(health, "time", SimpleNamespace(monotonic=lambda: 60 * i))
    monkeypatch.setattr(health, "shutil", SimpleNamespace(
        disk_usage=lambda _: SimpleNamespace(free=(21-i)*health.GIB//2)
    ))
    for i in range(21):
        process.memory_info.return_value.rss = (90 + i * 7) * health.MIB
        if i == 0:
            monitor.start()
        else:
            status = monitor.tick()
            assert ("утечка" in status) == (i >= 10)
    assert "Мало места" in status and "~0.02 ч" in status
    assert len(monitor.history) == 11
    (tmp_path / "summary.txt").write_text("Аномалии 42", encoding="utf-8")
    monitor.close()
    monitor.close()
    monitor.guard.close.assert_called_once()
    report = (tmp_path / "morning.txt").read_text(encoding="utf-8")
    assert "230.0 МиБ" in report and "Аномалии 42" in report


def test_missing_monitoring_is_nonfatal(monkeypatch, tmp_path):
    monitor = health.Health(tmp_path)
    monitor.guard = Mock()
    monitor.guard.start.side_effect = OSError()
    monitor.guard.active.return_value = False
    monitor.process = Mock()
    monitor.process.cpu_percent.side_effect = health.psutil.AccessDenied()
    monkeypatch.setattr(health, "shutil", Mock())
    health.shutil.disk_usage.side_effect = OSError()
    monitor.start()
    assert "Нет защиты" in monitor.tick() and "Диск недоступен" in monitor.status
    monitor.close()
    monitor.guard.close.assert_called_once()


def test_windows_restores_state(monkeypatch):
    api = Mock(return_value=0x80000000)
    kernel = SimpleNamespace(SetThreadExecutionState=api)
    monkeypatch.setattr(health, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(health, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=kernel)))
    guard = health.SleepGuard()
    guard.start()
    assert guard.active()
    guard.close()
    assert not guard.active()
    assert [call.args[0] for call in api.call_args_list] == [0x80000001, 0x80000000]


def test_mac_guard_tracks_worker(monkeypatch):
    factory = Mock()
    factory.return_value.poll.return_value = None
    monkeypatch.setattr(health, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(health.subprocess, "Popen", factory)
    guard = health.SleepGuard()
    guard.start()
    assert guard.active()
    assert factory.call_args.args[0][-2:] == ["-w", str(health.os.getpid())]
    guard.close()
    factory.return_value.terminate.assert_called_once()
