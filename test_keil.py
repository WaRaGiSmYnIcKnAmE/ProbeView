from keil import targets, scan
from symbols import Point
from analysis_engine import Signal


def test_keil(tmp_path):
    (tmp_path / "App").mkdir()
    (tmp_path / "App/types.h").write_text(
        "typedef enum {IDLE,ON=3,OFF} Mode;\n#define LIMIT 20u\n"
    )
    (tmp_path / "App/main.c").write_text("""#include "types.h"
volatile Mode state;
volatile unsigned wake;
int temperature;
void step(void){
    wake++;
    state=ON;
    assert(temperature <= LIMIT);
    // assert(wake < 30);
}""")
    proj = tmp_path / "board.uvprojx"
    proj.write_text(
        r"""<Project><Targets><Target><TargetName>Debug</TargetName><TargetOption><TargetCommonOption><Device>STM32L051C8</Device><OutputDirectory>.\Objects\</OutputDirectory><OutputName>test</OutputName></TargetCommonOption></TargetOption><Groups><Group><Files><File><FilePath>.\App\main.c</FilePath></File></Files></Group></Groups></Target></Targets></Project>"""
    )
    target = targets(proj)[0]
    assert target.axf == tmp_path / "Objects/test.axf"
    suggestions, writes, n, missing = scan(
        target, dict.fromkeys(["state", "wake", "temperature"], Point(0, 4, "I"))
    )
    assert n == 2 and missing == []
    rules = {s.key: s.rule for s in suggestions}
    assert rules == {
        "state": {"allowed": [0, 3, 4]},
        "wake": {"counter": True},
        "temperature": {"high": 20},
    }
    assert writes["wake"][0][2].endswith("main.c:6")
    signal = Signal(24, rules["state"])
    assert not signal.observe(3, 0, {})
    assert signal.observe(2, 1, {})
