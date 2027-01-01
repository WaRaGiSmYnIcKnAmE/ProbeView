"""SWD backends for Cortex-M AP0 and a local, read-only OpenOCD connection.

Only the acquisition worker uses these objects. No automatic probe switching.
"""

from contextlib import suppress
import os
import socket
import time

PROFILES = {
    "cmsis-dap": "CMSIS-DAP • DAPLink / RP",
    "picoprobe": "Picoprobe • Legacy",
    "jlink": "SEGGER J-Link",
    "openocd": "OpenOCD • localhost:6666",
}

CPUID = 0xE000ED00


def create(key):
    if key not in PROFILES:
        raise ValueError(f"Неизвестный адаптер {key}")
    return OpenOCD() if key == "openocd" else SWD(key)


def _width(address, size):
    if (
        type(address) is not int
        or type(size) is not int
        or address < 0
        or size <= 0
        or address + size > 1 << 32
    ):
        raise ValueError("Недопустимый адрес или размер чтения.")
    # Do not widen a peripheral read to a neighbouring register.
    if (address | size) % 4 == 0:
        return 4
    return 2 if (address | size) % 2 == 0 else 1


def _discover(key, serial):
    from pyocd.probe.cmsis_dap_probe import CMSISDAPProbe
    from pyocd.probe.jlink_probe import JLinkProbe
    from pyocd.probe.picoprobe import Picoprobe

    backend = {"cmsis-dap": CMSISDAPProbe, "picoprobe": Picoprobe, "jlink": JLinkProbe}[
        key
    ]
    devices = [
        p
        for p in backend.get_all_connected_probes(is_explicit=True)
        if not serial or p.unique_id == serial
    ]
    if not devices:
        hint = " Установите SEGGER J-Link Software." if key == "jlink" else ""
        raise ConnectionError(
            f"{PROFILES[key]} не найден. Проверьте USB и драйвер.{hint}"
        )
    if len(devices) != 1:
        raise ConnectionError("Оставьте один адаптер выбранного типа.")
    return devices[0]


def _session(probe, hz):
    from pyocd.core.session import Session

    class ProbeSession(Session):
        # pyOCD 0.47 runs pyocd_user.py from cwd even when no_config is true.
        def _load_user_script(self):
            pass

    return ProbeSession(
        probe,
        auto_open=False,
        no_config=True,
        target_override="cortex_m",
        project_dir=os.getcwd(),
        frequency=hz,
        options={"jlink.non_interactive": True},
    )


class SWD:
    supports_debug = True
    hz = 1_000_000  # Requested frequency, actual rate is probe-specific.

    def __init__(self, key):
        self.key = key
        self.serial = None
        self.version = PROFILES[key]
        self._session = self._ap = None

    def open(self, reset=False):
        from pyocd.coresight.ap import AccessPort, APv1Address, MEM_AP
        from pyocd.probe.debug_probe import DebugProbe

        if self._session is not None:
            raise RuntimeError("Адаптер уже подключён.")
        probe = _discover(self.key, self.serial)
        self.serial = probe.unique_id
        try:
            session = self._session = _session(probe, self.hz)
            # Skip target initialization: no device-specific unlock/halt/reset.
            session.open(init_board=False)
            dp = session.target.dp
            dp.connect(DebugProbe.Protocol.SWD)
            if reset:
                probe.reset()
            self._ap = AccessPort.create(dp, APv1Address(0))
            if not isinstance(self._ap, MEM_AP):
                raise ConnectionError("На AP0 отсутствует порт памяти.")
            self.read(CPUID, 4)
        except Exception:
            with suppress(Exception):
                self.close()
            # Session.close() does nothing if open() failed part-way.
            with suppress(Exception):
                if probe.is_open:
                    probe.close()
            raise

    def close(self):
        session, self._session = self._session, None
        self._ap = None
        if session is not None:
            session.close()

    def read(self, address, size):
        if self._ap is None:
            raise ConnectionError("Адаптер не подключён.")
        width = _width(address, size)
        if size == width:
            return self._ap.read_memory(address, width * 8).to_bytes(width, "little")
        data = bytes(self._ap.read_memory_block8(address, size))
        if len(data) != size:
            raise IOError(f"Неполное чтение по адресу 0x{address:08X}")
        return data

    def write_debug(self, address, value):
        if self._ap is None:
            raise ConnectionError("Адаптер не подключён.")
        if _width(address, 4) != 4 or not 0xE0000000 <= address < 0xE0100000:
            raise ValueError("Нужен выровненный адрес отладочного регистра Cortex-M.")
        self._ap.write32(address, value)
        self._ap.dp.flush()


class OpenOCD:
    """OpenOCD 0.12 Tcl RPC. Never evaluate external Tcl strings or start a server."""

    supports_debug = False
    version = "OpenOCD • локальный сервер"
    hz = 0  # SWD/JTAG clock configured by the server.
    _sock = None

    def open(self, reset=False):
        if self._sock is not None:
            raise RuntimeError("OpenOCD уже подключён.")
        if reset:
            raise ValueError("OpenOCD работает только на чтение. Отключите сброс.")
        try:
            self._sock = socket.create_connection(("127.0.0.1", 6666), timeout=2)
            self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.read(CPUID, 4)
        except Exception as exc:
            self.close()
            raise ConnectionError(
                f"Проверьте OpenOCD, Tcl 127.0.0.1:6666 и выбранную цель • {exc}"
            ) from exc

    def close(self):
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.close()

    def write_debug(self, address, value):
        raise NotImplementedError("В режиме OpenOCD запись регистров и DWT недоступны.")

    def _read_chunk(self, address, width, count):
        # Only numeric values accepted by _width() can enter the Tcl command.
        self._sock.sendall(
            f"read_memory 0x{address:08x} {width * 8} {count}\x1a".encode("ascii")
        )
        reply = bytearray()
        until = time.monotonic() + 2
        while b"\x1a" not in reply:
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Нет ответа OpenOCD.")
            self._sock.settimeout(remaining)
            packet = self._sock.recv(4096)
            if not packet:
                raise ConnectionError("OpenOCD закрыл соединение.")
            reply.extend(packet)
            if len(reply) > 16384:
                raise IOError("Слишком длинный ответ OpenOCD.")
        if not reply.endswith(b"\x1a") or reply.count(b"\x1a") != 1:
            raise IOError("Неверная граница ответа OpenOCD.")
        tokens = reply[:-1].split()
        try:
            if len(tokens) != count:
                raise ValueError()
            return b"".join(int(value, 0).to_bytes(width, "little") for value in tokens)
        except (ValueError, OverflowError) as exc:
            detail = reply[:120].decode("utf-8", "replace")
            raise IOError(f"Ошибка чтения OpenOCD 0x{address:08X} • {detail}") from exc

    def read(self, address, size):
        if self._sock is None:
            raise ConnectionError("OpenOCD не подключён.")
        width = _width(address, size)
        try:
            return b"".join(
                self._read_chunk(
                    address + offset, width, min(size - offset, 1024) // width
                )
                for offset in range(0, size, 1024)
            )
        except Exception:
            # Late replies after a timeout must not be used by a later command.
            self.close()
            raise
