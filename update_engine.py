"""Install authenticated releases per user. The original bundle stays intact."""

import hashlib
import os
from pathlib import Path
import platform
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from zipfile import ZipFile

import certifi
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from release_check import RELEASES, VERSION, version_key

PUBLIC = bytes.fromhex(
    "8248f9a2ed88bc997d52c51a22eb3c7597383da51f197f6f16e26bbc8b2b5e92"
)
LIMIT = 256 * 1024**2


def directory():
    home = Path.home()
    base = (
        home / "Library/Application Support"
        if sys.platform == "darwin"
        else Path(os.getenv("LOCALAPPDATA", home / "AppData/Local"))
    )
    return base / "ProbeView" / "updates"


def package(tag):
    key = version_key(tag)
    if not tag.startswith("v") or not key[-1] or key <= version_key(VERSION):
        raise ValueError("Нет более новой стабильной версии")
    if sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64"):
        suffix = "Windows-x64-Portable"
    elif sys.platform == "darwin" and platform.machine().lower() == "arm64":
        suffix = "macOS-arm64"
    else:
        raise ValueError("Платформа не поддерживается")
    return f"ProbeView-{tag[1:]}-{suffix}.zip"


def executable(folder):
    name = (
        "ProbeView.app/Contents/MacOS/ProbeView"
        if sys.platform == "darwin"
        else "ProbeView/ProbeView.exe"
    )
    return folder / name


def fetch(url, path, limit):
    ctx = ssl.create_default_context(cafile=certifi.where())
    req = urllib.request.Request(url, headers={"User-Agent": "ProbeView"})
    start = time.monotonic()
    with (
        urllib.request.urlopen(req, timeout=15, context=ctx) as response,
        path.open("xb") as out,
    ):
        if not response.url.startswith("https://"):
            raise ValueError("Требуется HTTPS")
        while chunk := response.read(128 * 1024):
            if out.tell() + len(chunk) > limit or time.monotonic() - start > 300:
                raise ValueError("Превышен размер пакета или время загрузки")
            out.write(chunk)


def verify(archive, signature):
    with archive.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").digest()
    try:
        Ed25519PublicKey.from_public_bytes(PUBLIC).verify(
            signature, archive.name.encode() + b"\n" + digest
        )
    except InvalidSignature:
        raise ValueError("Подпись пакета не подтверждена") from None


def env():
    return dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")


def prepare(tag):
    name = package(tag)
    base = directory()
    base.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(base).free < 2 * 1024**3:
        raise OSError("Для обновления нужно 2 ГиБ свободного места")
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        tmp = Path(tmp)
        archive = tmp / name
        sig = tmp / "signature"
        url = f"{RELEASES}/download/{tag}/{name}"
        fetch(url + ".sig", sig, 64)
        fetch(url, archive, LIMIT)
        verify(archive, sig.read_bytes())
        stage = tmp / "bundle"
        stage.mkdir()
        with ZipFile(archive) as z:
            if sum(item.file_size for item in z.infolist()) > 1024**3:
                raise ValueError("Слишком большой архив")
            if sys.platform != "darwin":
                z.extractall(stage)
        if sys.platform == "darwin":
            subprocess.run(
                ["/usr/bin/ditto", "-x", "-k", archive, stage], check=True, timeout=120
            )
        subprocess.run(
            [executable(stage), "--self-test"], check=True, timeout=90, env=env()
        )
        dest = base / (tag + "-" + os.urandom(6).hex())
        stage.rename(dest)
        return dest


def selected():
    import re

    base = directory()
    try:
        name = (base / "active").read_text(encoding="ascii")
        if not re.fullmatch(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[0-9a-f]{12}", name):
            return None
        folder = base / name
        if folder.is_symlink() or not executable(folder).is_file():
            return None
        return folder
    except (OSError, ValueError):
        return None


def activate(folder):
    base = directory()
    pointer = base / "active"
    if folder is None:
        pointer.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=base, delete=False) as f:
        f.write(folder.name.encode("ascii"))
    Path(f.name).replace(pointer)


def handoff():
    """Called by the original shortcut only. Roll back if the UI fails to start."""
    folder = selected()
    if not folder or Path(sys.executable).resolve().is_relative_to(
        directory().resolve()
    ):
        return False
    if version_key(folder.name.split("-")[0]) <= version_key(VERSION):
        return False
    try:
        child = subprocess.Popen([executable(folder), "--updated"], env=env())
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            return True
        if child.returncode == 0:
            return True
    except OSError:
        pass
    activate(None)
    return False
