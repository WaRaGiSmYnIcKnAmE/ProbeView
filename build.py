import sys
import subprocess
from pathlib import Path
import shutil

if __name__ == "__main__":
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--windowed",
            "--noconfirm",
            "--name",
            "ProbeView",
            "--collect-all",
            "libusb_package",
            "--collect-data",
            "pyocd",
            "--copy-metadata",
            "pyocd",
            "--collect-submodules",
            "pyocd.probe.stlink",
            "main.py",
        ],
        check=True,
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
