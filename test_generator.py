import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from generator import GeneratorDialog, discover, export_bundle, patch_bytes
from symbols import Point


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "src" / "demo.c"
    path.parent.mkdir()
    path.write_bytes(
        b"""unsigned count,other;
void shadow(int count){count++;}
void local(void){ unsigned count; count=1; }
void f(void){
    // count++;
    if (other) count++;
    if (other) {count=3;} else { ++count; }
    for(count=0;count<3;count++){}
    count+=1;
    other=1;
}
int main(void){f();return 0;}""".replace(b"\n", b"\r\n")
    )
    symbols = {"count": Point(0x20000000, 4, "I"), "other": Point(0x20000004, 4, "I")}
    return path, discover(SimpleNamespace(files=[path]), symbols)


def test_selective_export(project, tmp_path):
    path, (groups, sources, skipped) = project
    assert len(groups["count"]) == 3
    assert len(groups["other"]) == 1
    assert not skipped
    selected = groups["count"][:2]
    out = export_bundle(tmp_path, tmp_path, sources, selected, "rtc_ms", 64)
    assert (out / "changes.patch").read_bytes().count(b"PV_TRACE(count") == 2
    assert path.read_bytes() == sources[path]
    assert "788" in (out / "README.txt").read_text(encoding="utf-8")
    if shutil.which("git"):
        subprocess.run(
            ["git", "apply", str(out / "changes.patch")], cwd=tmp_path, check=True
        )
        assert b"if (other) count++;\r\n" in path.read_bytes()
        if shutil.which("gcc"):
            (tmp_path / "clock.c").write_text("unsigned rtc_ms(void){return 1;}")
            subprocess.run(
                [
                    "gcc",
                    "-std=c99",
                    "-I",
                    str(out),
                    str(path),
                    str(out / "probeview.c"),
                    str(tmp_path / "clock.c"),
                    "-o",
                    str(tmp_path / "demo.exe"),
                ],
                check=True,
            )
        with pytest.raises(ValueError):
            export_bundle(tmp_path, tmp_path, sources, selected, "rtc_ms", 64)


def test_invalid_args(project, tmp_path):
    _, (groups, sources, _) = project
    with pytest.raises(ValueError):
        patch_bytes(tmp_path, sources, groups["count"], "bad()")
    with pytest.raises(ValueError):
        patch_bytes(tmp_path, sources, groups["count"] + groups["other"], "clock_ms")
    with pytest.raises(ValueError):
        export_bundle(tmp_path, tmp_path, sources, groups["count"], "rtc_ms", 3)


def test_dialog(project, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    dlg = GeneratorDialog(None)
    _, (dlg.groups, dlg.sources, _) = project
    dlg.root = tmp_path
    dlg.channel.addItems(sorted(dlg.groups))
    dlg.list.item(0).setCheckState(Qt.Checked)
    assert dlg.save.isEnabled()
    assert "PV_TRACE" in dlg.diff.toPlainText()
    dlg.channel.setCurrentIndex(1)
    assert not dlg.save.isEnabled()
    dlg.close()
