import unittest
from unittest.mock import Mock, call, patch

from probe import Probe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.usb = Mock(is_open=True)
        self.link = Mock(DP_PORT=0xFFFF, hw_version=2)
        self.link.read_dap_register.return_value = 0xF0000000
        self.link.read_mem32.return_value = [0, 0, 0, 0]
        self.enterContext(patch("probe._discover", return_value=(self.usb, self.link)))
        self.probe = Probe()
        self.addCleanup(self.probe.close)

    def test_attach_without_reset(self):
        self.probe.open(False)
        link = self.link
        self.assertEqual(
            link.method_calls,
            [
                call.open(),
                call.set_swd_frequency(4_600_000),
                call.enter_debug(link.Protocol.SWD),
                call.write_dap_register(0xFFFF, 4, 0x50000F00),
                call.read_dap_register(0xFFFF, 4),
                call.open_ap(0),
                call.read_mem32(0xE000ED00, 4, 0, 0),
            ],
        )

    def test_v3_uses_fastest_advertised_speed(self):
        self.link.hw_version = 3
        self.link.get_com_frequencies.return_value = (1000, [1000, 24000, 4000])
        self.link.set_com_frequency.return_value = 24000
        self.probe.open()
        self.link.set_com_frequency.assert_called_once_with(
            self.link.Protocol.SWD, 24000000
        )
        self.assertEqual(self.probe.hz, 24000000)

    def test_reset_once(self):
        with patch("probe.sleep"):
            self.probe.open(True)
        self.link.target_reset.assert_called_once_with()
        self.probe.close()
        self.probe.close()
        self.link.close.assert_called_once_with()
        with self.assertRaises(ConnectionError):
            self.probe.read(0, 4)

    def test_widths_and_bounds(self):
        self.probe.open()
        for addr, size, width in [(4, 8, 32), (2, 2, 16), (3, 4, 8), (0, 1, 8)]:
            reader = getattr(self.link, f"read_mem{width}")
            reader.return_value = list(range(size))
            self.assertEqual(self.probe.read(addr, size), bytes(range(size)))
            reader.assert_called_with(addr, size, 0, 0)
        for args in [(-1, 4), (0xFFFFFFFF, 2), (0, 0), (0, -1)]:
            with self.assertRaises(ValueError):
                self.probe.read(*args)
        with self.assertRaises(IOError):
            self.probe.read(0, 4)

    def test_failed_connection_releases_usb(self):
        self.link.read_dap_register.return_value = 0
        self.link.close.side_effect = OSError("USB")
        with patch("probe.monotonic", side_effect=[0, 2]):
            with self.assertRaises(TimeoutError):
                self.probe.open()
        self.usb.close.assert_called_once_with()
        with self.assertRaises(ConnectionError):
            self.probe.read(0, 4)


if __name__ == "__main__":
    unittest.main()
