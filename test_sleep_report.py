from datetime import UTC, datetime

import pytest

from sleep_report import channels, report


def log(tmp_path, values):
    f = tmp_path / "variables.txt"
    f.write_text(
        "".join(
            f"{datetime.fromtimestamp(i * 8, UTC).isoformat()}\twake\t0\t{v}\t0\n"
            for i, v in enumerate(values)
        ),
        encoding="utf-8",
    )
    return f


def test_counter_gap(tmp_path):
    file = log(tmp_path, [0, 1, 2, 5, 0, 1, 100, 101, 102])
    (tmp_path / "anomalies.txt").write_text(
        "1970-01-01T00:00:47+00:00\tSWD\tРазрыв связи\tUSB\n", encoding="utf-8"
    )
    result = report(file, "wake")
    assert "Снижений 1 • пропущенных значений 2" in result
    assert "границ данных 1" in result
    assert "Период • 2 • среднее 8.0000" in result
    assert channels(tmp_path) == [("wake", file)]


def test_trace_rollover(tmp_path):
    file = log(tmp_path, [0, 1, 0, 1, 0, 1])
    times = [2**32 - 200, 2**32 - 100, 100, 7900, 7950, 15900]
    (tmp_path / "trace.txt").write_text(
        "seq\tms\thex\n" + "".join(f"{i}\t{t}\t00\n" for i, t in enumerate(times))
    )
    out = report(file, "wake", True, trace=True)
    assert "Период • 2 • среднее 8.0000" in out
    assert "Бодрствование • 2 • среднее 0.1250" in out
    assert "Дольше 100 мс • 1" in out
    assert "границ данных 0" in out


def test_bad_data(tmp_path):
    file = log(tmp_path, [0, 1, 2])
    with pytest.raises(ValueError):
        report(file, "wake", True)
    (tmp_path / "trace.txt").write_text("seq\tms\thex\n1\t1\t1\n")
    with pytest.raises(ValueError):
        report(file, "wake", trace=True)
