import pytest

from fault import describe


def snapshot(core=0xC60):
    return {
        "cpuid": core << 4,
        "fault": {"ICSR": 3},
        "registers": {"PC": 0x08000010, "LR": 0xFFFFFFFD, "xPSR": 0x1000003},
        "stacks": {"PSP": [0, 1, 2, 3, 12, 0x08000021, 0x08000044, 0x01000000]},
        "locations": {
            "0x08000044": {"file": "main.c", "line": 75, "function": "step"},
            "0x08000020": {"function": "resume"},
        },
    }


def test_m0_plus():
    s = snapshot()
    report = describe(s)
    for t in (
        "Cortex-M0+",
        "HardFault",
        "PSP",
        "step",
        "main.c:75",
        "resume",
        "ARMv6-M",
    ):
        assert t in report
    s["registers"]["xPSR"] = 0x1000000
    assert "main.c" not in describe(s)


def test_fault_bits():
    s = snapshot(0xC24)
    s["fault"].update(
        HFSR=1 << 30, CFSR=(1 << 9) | (1 << 10) | (1 << 25), BFAR=0xDEADBEEF
    )
    report = describe(s)
    assert "FORCED" in report and "IMPRECISERR" in report and "DIVBYZERO" in report
    assert "DEADBEEF" not in report
    s["fault"]["CFSR"] |= 1 << 15
    assert "DEADBEEF" in describe(s)
    s["fault"]["CFSR"] |= 1 << 12
    assert "main.c" not in describe(s)


def test_unreliable_frame():
    s = snapshot()
    s["stacks"]["PSP"][-1] = 0
    assert "main.c" not in describe(s)
    s["stacks"]["PSP"] = []
    assert "не хватает" in describe(s)
    s["registers"]["LR"] = 0x8000001
    assert "EXC_RETURN" in describe(s)


@pytest.mark.parametrize("s", [{}, None, {"cpuid": 2, "registers": {}, "fault": {}}])
def test_bad_input(s):
    with pytest.raises((ValueError, TypeError)):
        describe(s)
