from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from compare_sessions import compare


def session(path: Path, items, day=1, interrupt=None):
    path.mkdir()

    def stamp(ms):
        return (
            datetime(2026, 1, day, tzinfo=UTC) + timedelta(milliseconds=ms)
        ).isoformat()

    (path / "variables.txt").write_text(
        "".join(f"{stamp(ms)}\t{k}\t0x01\t{v}\t-\n" for ms, k, v in items),
        encoding="utf-8",
    )
    if interrupt is not None:
        (path / "anomalies.txt").write_text(
            f"{stamp(interrupt)}\tSWD\tРазрыв связи\tUSB\n", encoding="utf-8"
        )
    return path


def test_aligned(tmp_path):
    a = session(tmp_path / "a", [(0, "x", 3), (100, "x", 2), (110, "old", 5)])
    b = session(tmp_path / "b", [(0, "x", 3), (104, "x", 1), (111, "new", 8)], day=2)
    result = compare(a, b, window_ms=4)
    assert (
        "Первое отличие • x" in result
        and "Только в A • old" in result
        and "Только в B • new" in result
    )
    assert "Первое отличие" not in compare(a, b, 1, 4)
    assert "пар 1 " in compare(a, b, 0, 3)


def test_gap(tmp_path):
    a = session(tmp_path / "a", [(0, "x", 0), (90, "x", 1), (100, "x", 2)])
    b = session(tmp_path / "b", [(0, "x", 0), (100, "x", 2)], interrupt=80)
    result = compare(a, b)
    assert "исключено при разрывах 1" in result and "пар 2 " in result
    assert "Первое отличие" not in result


def test_trailing_and_uint64(tmp_path):
    a = session(tmp_path / "a", [(0, "x", 2**63), (90, "x", 4)])
    b = session(tmp_path / "b", [(0, "x", 2**63 + 1)], interrupt=20)
    result = compare(a, b)
    assert "исключено при разрывах 1" in result and "Первое отличие • x" in result
    assert str(2**63 + 1) in result


def test_bad_input(tmp_path):
    with pytest.raises(ValueError):
        compare(tmp_path, tmp_path)
