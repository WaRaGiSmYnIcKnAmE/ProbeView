from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

from symbols import Point, load_svd, load_symbols


class SymbolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "image"

    def test_svd(self):
        self.file.write_text("""<device xmlns="urn:svd"><peripherals>
          <peripheral><name>A</name><baseAddress>0x40000000</baseAddress>
          <registers>
            <register><name>CTL%s</name><dim>2</dim><dimIncrement>4</dimIncrement>
            <addressOffset>0</addressOffset><size>16</size></register>
            <register><name>TX</name><access>write-only</access>
            <addressOffset>8</addressOffset></register>
            <register><name>RX</name><addressOffset>12</addressOffset>
            <fields><field><readAction>clear</readAction></field></fields></register>
          </registers></peripheral>
          <peripheral derivedFrom="A"><name>B</name>
          <baseAddress>0x40001000</baseAddress></peripheral>
        </peripherals></device>""")
        result = load_svd(str(self.file))
        self.assertEqual(set(result["A"]), {"CTL0", "CTL1"})
        self.assertEqual(result["B"]["CTL1"], Point(0x40001004, 2, "H"))

    @unittest.skipUnless(
        sys.platform == "linux"
        and platform.machine() == "x86_64"
        and shutil.which("gcc")
        and shutil.which("as")
        and shutil.which("ld"),
        "requires GNU x86 tools",
    )
    def test_elf(self):
        subprocess.run(
            [
                "gcc",
                "-m32",
                "-gdwarf-4",
                "-ffreestanding",
                "-no-pie",
                "-nostdlib",
                "-x",
                "c",
                "-",
                "-o",
                str(self.file),
            ],
            input=b"""volatile struct {int count; float temp;} stats;
                       struct { union { unsigned word; float temp; struct {unsigned ready:1; signed error:3;} flags;} data; union {unsigned seq; int alias;}; } sensor;
                       unsigned short values[3]; void _start(void) {}""",
            check=True,
        )
        points = load_symbols(str(self.file))
        self.assertEqual(points["stats.count"].fmt, "i")
        self.assertEqual(
            points["stats.temp"], Point(points["stats.count"].address + 4, 4, "f")
        )
        self.assertEqual(
            points["values[2]"], Point(points["values[0]"].address + 4, 2, "H")
        )

        self.assertEqual(points["sensor"].fmt, "struct")
        self.assertEqual(points["sensor.data"].fmt, "union")
        self.assertEqual(
            points["sensor.data.temp"].address, points["sensor.data.word"].address
        )
        self.assertEqual(points["sensor.seq"].address, points["sensor.alias"].address)
        error = points["sensor.data.flags.error"]
        self.assertEqual(error.row("error", bytes([0x0D]), "")[4], "-2")
