"""Run the real supervisor against an isolated, deterministic worker."""

from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture(scope="module")
def watchdog(tmp_path_factory):
    rustc = shutil.which("rustc")
    if not rustc:
        pytest.skip("rustc unavailable")
    binary = tmp_path_factory.mktemp("rust") / "watchdog.exe"
    source = Path(__file__).with_name("watchdog.rs")
    subprocess.run([rustc, source, "-o", binary], check=True, timeout=90)
    return binary


WORKER = """
from pathlib import Path
import os, sys
attempts = Path("attempts")
with attempts.open("a") as out:
    out.write("started\\n")
Path("heartbeat").write_text(str(os.getpid()))
if len(attempts.read_text().splitlines()) == 1:
    if sys.argv[1] == "stop":
        Path("STOP").touch()
    os._exit(42 if sys.argv[1] == "fatal" else 7)
"""


@pytest.mark.parametrize("scenario,starts", [("crash", 2), ("stop", 1), ("fatal", 1)])
def test_worker_exit_policy(watchdog, tmp_path, scenario, starts):
    subprocess.run(
        [watchdog, sys.executable, "-c", WORKER, scenario],
        cwd=tmp_path,
        timeout=20,
        check=True,
    )
    assert (tmp_path / "attempts").read_text().splitlines() == ["started"] * starts
    log = (tmp_path / "watchdog.txt").read_text()
    assert log.count("starting acquisition") == starts
    assert log.count("gap, retry without target reset") == starts - 1
    first_exit = log.split("worker ", 1)[1].splitlines()[0].lower()
    if scenario == "fatal":
        assert "42" in first_exit or "0x2a" in first_exit


def test_stopped_session_never_launches_worker(watchdog, tmp_path):
    (tmp_path / "STOP").touch()
    subprocess.run(
        [watchdog, sys.executable, "-c", WORKER, "crash"],
        cwd=tmp_path,
        timeout=10,
        check=True,
    )
    assert not (tmp_path / "attempts").exists()
