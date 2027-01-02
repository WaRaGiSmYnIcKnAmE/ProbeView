import pytest

from endurance import run, validate


@pytest.mark.parametrize("hours", [12, 24, 72])
def test_overnight_recovery_and_bounds(tmp_path, hours):
    validate(run(tmp_path, hours))
