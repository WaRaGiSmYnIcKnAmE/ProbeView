import hashlib
from pathlib import Path
from types import SimpleNamespace
import subprocess
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
import update_engine as e


@pytest.fixture
def local(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(e, "PUBLIC", key.public_key().public_bytes_raw())
    monkeypatch.setattr(e, "directory", lambda: tmp_path / "versions")
    monkeypatch.setattr(
        e,
        "sys",
        SimpleNamespace(platform="win32", executable=str(tmp_path / "original.exe")),
    )
    monkeypatch.setattr(e.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(
        e.shutil, "disk_usage", lambda _: SimpleNamespace(free=4 * 1024**3)
    )
    archive = tmp_path / e.package("v1.2.0")
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("ProbeView/ProbeView.exe", b"fixture")
    signature = key.sign(
        archive.name.encode() + b"\n" + hashlib.sha256(archive.read_bytes()).digest()
    )

    def fake_fetch(url, path, limit):
        assert url.startswith(e.RELEASES + "/download/v1.2.0/" + archive.name)
        path.write_bytes(signature if url.endswith(".sig") else archive.read_bytes())

    monkeypatch.setattr(e, "fetch", fake_fetch)
    return archive, signature


def test_reject_modified_or_renamed(local):
    archive, sig = local
    e.verify(archive, sig)
    renamed = archive.with_name("ProbeView-1.3.0-Windows-x64-Portable.zip")
    renamed.write_bytes(archive.read_bytes())
    with pytest.raises(ValueError):
        e.verify(renamed, sig)
    archive.write_bytes(b"tamper")
    with pytest.raises(ValueError):
        e.prepare("v1.2.0")
    assert not list(e.directory().iterdir())


def test_install_and_rollback(local, monkeypatch):
    def smoke(args, **kw):
        assert Path(args[0]).is_file() and args[1] == "--self-test"

    monkeypatch.setattr(e.subprocess, "run", smoke)
    staged = e.prepare("v1.2.0")
    assert e.selected() is None
    e.activate(staged)
    assert e.selected() == staged

    def fail(*args, **kwargs):
        raise OSError("failed to start")

    monkeypatch.setattr(e.subprocess, "Popen", fail)
    assert not e.handoff()
    assert e.selected() is None


def test_self_test_failure(local, monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(3, "smoke")

    monkeypatch.setattr(e.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        e.prepare("v1.2.0")
    assert e.selected() is None


def test_platform_and_versions(local):
    for tag in ("v1.0.0", "v1.2.0-dev", "v1.2.0/evil"):
        with pytest.raises(ValueError):
            e.package(tag)
    e.sys.platform = "darwin"
    e.platform.machine = lambda: "arm64"
    assert e.package("v1.2.0") == "ProbeView-1.2.0-macOS-arm64.zip"


def test_update_blocked_while_recording(monkeypatch):
    from main import QApplication, Monitor
    from update_ui import idle

    app = QApplication.instance() or QApplication([])
    w = Monitor()
    try:
        monkeypatch.setattr("recovery.find", lambda _: None)
        assert idle(w)
        w.log = object()
        assert not idle(w)
        w.log = None
        monkeypatch.setattr("recovery.find", lambda _: ("session", "worker"))
        assert not idle(w)
    finally:
        w.log = None
        w.close()
