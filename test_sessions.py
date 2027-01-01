from sessions import Live, files, records, gaps


def test_sessions_stream(tmp_path):
    p = tmp_path / "reg_TIM2.txt"
    p.write_text(
        "time\tname\taddress\tvalue\thex\n2026-01-02T00:00:00+00:00\tCNT\t0x01\t43\t0x2B\ntruncated"
    )
    assert files(tmp_path) == [p]
    assert list(records(p))[0][1:] == ("TIM2.CNT", 43)
    assert not gaps(tmp_path)


def test_live():
    live = Live()
    live.publish([("", "now", "x", "", "4.5", "")], 1)
    live.publish([], 2)
    assert live.samples() == [(1, {"x": 4.5}), (2, {})]
