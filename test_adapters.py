from unittest.mock import Mock, patch

import pytest

import adapters


def test_discovery_identity():
    first = Mock(unique_id="one")
    second = Mock(unique_id="two")
    with patch(
        "pyocd.probe.cmsis_dap_probe.CMSISDAPProbe.get_all_connected_probes",
        return_value=[first, second],
    ):
        with pytest.raises(ConnectionError):
            adapters._discover("cmsis-dap", None)
        assert adapters._discover("cmsis-dap", "two") is second
        with pytest.raises(ConnectionError):
            adapters._discover("cmsis-dap", "missing")


def test_session_ignores_scripts(tmp_path, monkeypatch):
    from pyocd.probe.debug_probe import DebugProbe

    class Device(DebugProbe):
        unique_id = "mock"

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyocd_user.py").write_text("open('unexpected', 'w').close()")
    session = adapters._session(Device(), 1_000_000)
    assert session.target.dp is not None
    assert not (tmp_path / "unexpected").exists()


@pytest.mark.parametrize("profile", ["cmsis-dap", "jlink", "picoprobe"])
def test_open_read_write_and_close(profile):
    from pyocd.coresight.ap import MEM_AP
    from pyocd.probe.debug_probe import DebugProbe

    probe = Mock(unique_id="abc")
    session = Mock()
    ap = Mock(spec=MEM_AP)
    ap.dp = session.target.dp
    ap.read_memory.return_value = 0x4123
    ap.read_memory_block8.return_value = list(range(7))
    with (
        patch("adapters._discover", return_value=probe) as discover,
        patch("adapters._session", return_value=session),
        patch("pyocd.coresight.ap.AccessPort.create", return_value=ap),
    ):
        dev = adapters.create(profile)
        dev.open(False)
        probe.reset.assert_not_called()
        session.open.assert_called_once_with(init_board=False)
        session.target.dp.connect.assert_called_once_with(DebugProbe.Protocol.SWD)
        ap.read_memory.assert_called_once_with(adapters.CPUID, 32)
        assert dev.read(0x40000002, 2) == b"\x23\x41"
        ap.read_memory.assert_called_with(0x40000002, 16)
        assert dev.read(0x20000001, 7) == bytes(range(7))
        dev.write_debug(0xE000EDF0, 0xA05F0001)
        ap.write32.assert_called_once_with(0xE000EDF0, 0xA05F0001)
        session.target.dp.flush.assert_called_once_with()
        with pytest.raises(ValueError):
            dev.write_debug(0x20000000, 0)
        dev.close()
        dev.close()
        session.close.assert_called_once_with()
        with pytest.raises(ConnectionError):
            dev.read(0, 4)
        dev.open(True)
        discover.assert_called_with(profile, "abc")
        probe.reset.assert_called_once_with()
        dev.close()


def test_openocd():
    sock = Mock()
    sock.recv.side_effect = [
        b"0x410",
        b"cc601\x1a",
        b"0x01 2 3\x1a",
        b"0x4444\x1a",
        b"invalid target\x1a",
    ]
    dev = adapters.create("openocd")
    with patch("socket.create_connection", return_value=sock) as connect:
        with pytest.raises(ValueError):
            dev.open(True)
        connect.assert_not_called()
        dev.open()
        connect.assert_called_once_with(("127.0.0.1", 6666), timeout=2)
        assert dev.read(0x20000001, 3) == bytes([1, 2, 3])
        sock.sendall.assert_called_with(b"read_memory 0x20000001 8 3\x1a")
        assert dev.read(0x40000002, 2) == b"DD"
        sock.sendall.assert_called_with(b"read_memory 0x40000002 16 1\x1a")
        with pytest.raises(NotImplementedError):
            dev.write_debug(0xE000EDF0, 0)
        with pytest.raises(ValueError):
            dev.read(0xFFFFFFFF, 4)
        with pytest.raises(IOError):
            dev.read(0, 4)
        sock.close.assert_called_once()
        dev.close()
