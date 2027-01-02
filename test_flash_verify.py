import struct
from threading import Event
from unittest.mock import Mock
import pytest
from flash_verify import compare, BASE


def elf(tmp_path, segments):
    header = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\1\1\1",
        2,
        40,
        1,
        BASE,
        52,
        0,
        0,
        52,
        32,
        len(segments),
        40,
        0,
        0,
    )
    offset = 52 + 32 * len(segments)
    for addr, data in segments:
        header += struct.pack(
            "<8I", 1, offset, 0x20000000, addr, len(data), len(data) + 20, 5, 1
        )
        offset += len(data)
    path = tmp_path / "test.axf"
    path.write_bytes(header + b"".join(d for _, d in segments))
    return path


def test_split_mismatch(tmp_path):
    p = elf(tmp_path, [(BASE + 255, b"A" * 257), (0x20000000, b"X")])
    dev = Mock()
    dev.read.side_effect = [b"B", b"A" * 256]
    result = compare(dev, p, 64, Event(), [""])
    dev.open.assert_called_once_with(False)
    dev.close.assert_called_once()
    assert [c.args for c in dev.read.call_args_list] == [
        (BASE + 255, 1),
        (BASE + 256, 256),
    ]
    assert (
        "0x080000FF    41    42" in result
        and "частичное" in result
        and "257 Б" in result
    )


@pytest.mark.parametrize(
    "segments",
    [[(BASE + 65535, b"ab")], [(0x20000000, b"ab")], [(BASE, b"ab"), (BASE + 1, b"c")]],
)
def test_invalid_before_open(tmp_path, segments):
    dev = Mock()
    with pytest.raises(ValueError):
        compare(dev, elf(tmp_path, segments), 64, Event(), [""])
    dev.open.assert_not_called()


def test_short_and_cancel(tmp_path):
    dev = Mock()
    dev.read.return_value = b""
    p = elf(tmp_path, [(BASE, b"ab")])
    with pytest.raises(IOError):
        compare(dev, p, 64, Event(), [""])
    dev.close.assert_called_once()
    dev.read.return_value = b"ab"
    assert "совпадают" in compare(dev, p, 64, Event(), [""])
    stop = Event()
    stop.set()
    assert "отменена" in compare(dev, p, 64, stop, [""])
    assert dev.open.call_count == 2
