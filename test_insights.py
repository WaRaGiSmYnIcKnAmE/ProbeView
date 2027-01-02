import gzip
from insights import explain
from health import Health

HEADER = "time\tchannel\ttype\treason\n"
PAIR = "2026-01-01T10:00:00\tspeed\tСкачок\t0 → 7\n2026-01-01T10:00:01\tflag\tНовый переход\t1 → 11\n"


def test_rank_and_pairs(tmp_path):
    (tmp_path / "parts").mkdir()
    with gzip.open(
        tmp_path / "parts" / "anomalies.txt.00000001.gz", "wt", encoding="utf-8"
    ) as f:
        f.write(HEADER + PAIR)
    (tmp_path / "anomalies.txt").write_text(
        HEADER + PAIR + "2026-01-01T10:00:05\tICSR\tHardFault\t3\n", encoding="utf-8"
    )
    result = explain(tmp_path)
    assert "1. ICSR" in result and "Скачок × 2" in result and "в пределах 1 с" in result
    assert "только часть" in explain(tmp_path, 0)


def test_morning_gaps(tmp_path):
    monitor = Health(tmp_path)
    monitor.start()
    (tmp_path / "anomalies.txt").write_text(
        HEADER + PAIR + "bad\n2026-01-01T10:00:02\tSWD\tРазрыв связи\tUSB\n",
        encoding="utf-8",
    )
    monitor.close()
    report = (tmp_path / "morning.txt").read_text(encoding="utf-8")
    assert "Есть разрывы" in report and "повреждённых строк • 1" in report


def test_missing(tmp_path):
    assert "Нет anomalies" in explain(tmp_path)
    (tmp_path / "anomalies.txt").write_text(HEADER)
    assert "не гарантирует" in explain(tmp_path)
