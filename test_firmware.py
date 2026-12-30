from unittest.mock import Mock, patch, call
import pytest
import firmware
from probe import Probe, select_device


def test_filter_versions():
    v2 = Mock(version_name="V2")
    v3 = Mock(version_name="V3")
    assert select_device([v2, v3], "mini", None) is v2
    assert select_device([v2, v3], "V3", None) is v3
    with pytest.raises(ConnectionError):
        select_device([v2, v3], "auto", None)
    with pytest.raises(ConnectionError):
        select_device([v2], "V3", None)


def test_mini_fallback_single_reset():
    link = Mock(hw_version=2, DP_PORT=0xFFFF)
    link.read_dap_register.return_value = 0xA0000000
    link.read_mem32.side_effect = [bytes(4), bytes.fromhex("00c60c41")]
    dev = Probe("mini")
    with patch("probe._discover", return_value=(Mock(), link)), patch("probe.sleep"):
        dev.open(True)
        assert link.set_swd_frequency.call_args_list == [call(4600000), call(1800000)]
        link.target_reset.assert_called_once()
        dev.close()


@pytest.mark.parametrize(
    "version,extra,expected",
    [
        ("V2", None, ("V2", "V2J35S7")),
        ("V2-1", None, ("V2-1", "V2J35M7")),
        ("V3", [3, 1, 18, 12, 7, 0], ("V3SET", "V3J18M12B7S1")),
    ],
)
def test_version_read_without_target(version, extra, expected):
    usb = Mock(version_name=version)
    usb.transfer.side_effect = [
        ((int(version[1]) << 12) | (35 << 6) | 7).to_bytes(2, "big"),
        extra,
    ]
    with patch("firmware._discover", return_value=(usb, None)):
        assert firmware.installed("auto") == expected
        usb.close.assert_called_once()


def test_offline():
    with (
        patch("firmware.installed", return_value=("V2", "V2J35S7")),
        patch("firmware.catalog", side_effect=TimeoutError),
    ):
        text = firmware.check("mini")
        assert "Офлайн" in text and "V2J35S7" in text and "V2J49S7" in text
