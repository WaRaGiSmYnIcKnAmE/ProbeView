import json

from cause import explain


def test_observations(tmp_path):
    folder = tmp_path / "Anomaly_00001"
    folder.mkdir()
    (tmp_path / "rules.json").write_text(
        json.dumps({"rules": {"tick": {"origins": ["main.c:29"]}}})
    )
    (folder / "report.txt").write_text(
        "2026-01-02T10:00:00+00:00\ttick\tПауза\t16 с\n", encoding="utf-8"
    )
    (folder / "before.txt").write_text(
        "garbage\n"
        + "".join(
            f"2026-01-02T09:59:{seconds}+00:00\tRCC.CSR\t0x01\t{value}\t0x01\n"
            for seconds, value in [(58, 1), (59, 3), (60, 42)]
        )
    )
    (folder / "CPU_00001").mkdir()
    (folder / "CPU_00001/cpu.json").write_text(
        json.dumps({"registers": {"PC": 123}, "fault": {"HFSR": 5}})
    )
    report = explain(folder)
    assert "main.c:29" in report and "−1000.00 мс" in report
    assert "изменённые биты 0x2" in report and "PC 0x0000007B" in report
    assert "42" not in report and report.index("1. Флаги") < report.index("2. −1000.00")


def test_missing(tmp_path):
    assert "Нет событий" in explain(tmp_path)
    (tmp_path / "report.txt").write_text(
        "2026-01-01T22:00:00+03:00\tcount\tВозможный сброс\t1 → 0\n", encoding="utf-8"
    )
    assert "переполнении" in explain(tmp_path)
