from telemetry import decode
import pytest


def test_packet():
    assert decode(b'{"x":4,"sensor.temp":3.5}')[1][4] == "3.5"
    for line in (b"null", b'{"x":NaN}', b'{"x":"1"}', b'{"x":[1]}', b'{"a\\tb":1}'):
        with pytest.raises(ValueError):
            decode(line)
