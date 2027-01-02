import sys
from zipfile import ZipFile
import subprocess
from pathlib import Path
import shutil

if __name__ == "__main__":
    from night import binary

    native = [
        arg
        for tool in ("watchdog", "planner")
        for arg in ("--add-binary", str(binary(tool)) + ":.")
    ]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--windowed",
            *native,
            "--noconfirm",
            "--name",
            "ProbeView",
            "--collect-all",
            "libusb_package",
            "--collect-all",
            "pylink",
            "--collect-submodules",
            "pyocd.probe.pydapaccess.interface",
            "--add-data",
            "probeview_trace.h:.",
            "--collect-all",
            "cmsis_pack_manager",
            "--collect-data",
            "pyocd",
            "--copy-metadata",
            "pyocd",
            "--collect-submodules",
            "pyocd",
            "main.py",
        ],
        check=True,
    )
    import os

    binary = {
        "darwin": "dist/ProbeView.app/Contents/MacOS/ProbeView",
        "win32": "dist/ProbeView/ProbeView.exe",
    }.get(sys.platform, "dist/ProbeView/ProbeView")
    subprocess.run(
        [binary, "--self-test"],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        check=True,
        timeout=60,
    )
    if sys.platform == "darwin":
        subprocess.run(
            [
                "ditto",
                "-c",
                "-k",
                "--keepParent",
                "dist/ProbeView.app",
                "ProbeView-macOS.zip",
            ],
            check=True,
        )
    else:
        shutil.make_archive(
            "ProbeView-" + sys.platform, "zip", Path("dist"), "ProbeView"
        )

    archive = (
        "ProbeView-macOS.zip"
        if sys.platform == "darwin"
        else "ProbeView-" + sys.platform + ".zip"
    )
    with ZipFile(archive, "a") as out:
        out.write("probeview_trace.h")
        out.write("KEIL.md")
        for guide in Path("docs").glob("*.md"):
            out.write(guide)
