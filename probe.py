"""ST-LINK over USB, SWD, one Cortex-M system memory access port (AP0)."""

from contextlib import suppress
from time import monotonic, sleep


PROFILES = {
    "auto": "ST-Link • Авто",
    "V2": "ST-Link V2",
    "mini": "ST-Link V2 Mini • USB-стик",
    "V2-1": "ST-Link V2-1",
    "V3": "ST-Link V3",
}


def select_device(devices, profile, serial):
    version = "V2" if profile == "mini" else profile
    matches = [
        d
        for d in devices
        if (version == "auto" or d.version_name == version)
        and (not serial or d.serial_number == serial)
    ]
    if not matches:
        raise ConnectionError(
            f"{PROFILES[profile]} не найден. Проверьте USB, драйвер и выбранную версию."
        )
    if len(matches) != 1:
        raise ConnectionError(
            "Оставьте один адаптер выбранной версии. V2 и Mini имеют одинаковый USB ID."
        )
    return matches[0]


def _discover(profile, serial):
    # Keep USB discovery and pyOCD's target database off the UI startup path.
    from pyocd.probe.stlink.stlink import STLink
    from pyocd.probe.stlink.usb import STLinkUSBInterface

    devices = STLinkUSBInterface.get_all_connected_devices()
    device = select_device(devices, profile, serial)
    return device, STLink(device)


def _power_up(link):
    # ADIv5 DP CTRL/STAT. Request debug and system power, without touching
    # DHCSR, DEMCR or firmware memory. Wait for both power acknowledgements.
    ctrl_stat = 0x04
    ack = 0xA0000000
    link.write_dap_register(link.DP_PORT, ctrl_stat, 0x50000F00)
    deadline = monotonic() + 1
    while link.read_dap_register(link.DP_PORT, ctrl_stat) & ack != ack:
        if monotonic() >= deadline:
            raise TimeoutError("Нет ответа SWD. Проверьте питание и подключение МК.")
        sleep(0.01)


class Probe:
    """Use from one worker thread. A reset requires a physical NRST wire."""

    def __init__(self, profile="auto"):
        self.profile = profile
        self.serial = None
        self._link = None
        self._device = None

    def open(self, reset: bool = False) -> None:
        if self._link is not None:
            raise RuntimeError("ST-LINK уже подключён.")
        device, link = _discover(self.profile, self.serial)
        try:
            link.open()
            self._device, self._link = device, link
            if self.serial and self.serial != link.serial_number:
                raise ConnectionError("Ожидание исходного ST-LINK")
            self.serial = link.serial_number
            self.version = f"{device.version_name} • {link.version_str}"
            if self.profile == "mini":
                if link.hw_version != 2:
                    raise ConnectionError("Для Mini требуется совместимая прошивка V2")
                self._open_mini(link, reset)
                return
            if link.hw_version >= 3:
                _, rates = link.get_com_frequencies(link.Protocol.SWD)
                if not rates or max(rates) <= 0:
                    raise ConnectionError("Нет частот SWD")
                self.hz = 1000 * link.set_com_frequency(
                    link.Protocol.SWD, 1000 * max(rates)
                )
            else:
                from pyocd.probe.stlink.constants import SWD_FREQ_MAP

                self.hz = max(SWD_FREQ_MAP)
                link.set_swd_frequency(self.hz)
            link.enter_debug(link.Protocol.SWD)
            if reset:
                link.target_reset()  # One probe-driven NRST pulse.
                sleep(0.1)
            _power_up(link)
            link.open_ap(0)
            self.read(0xE000ED00, 4)  # Verify AP0 access via read-only CPUID.
        except Exception:
            with suppress(Exception):
                if self._link is not None:
                    self.close()
                elif device.is_open:
                    device.close()
            raise

    def _open_mini(self, link, reset):
        from pyocd.probe.stlink.constants import SWD_FREQ_MAP

        # Some V2 sticks cannot sustain the fastest clock. Verify before accepting it.
        rates = sorted(SWD_FREQ_MAP, reverse=True)
        for rate in rates:
            try:
                link.set_swd_frequency(rate)
                link.enter_debug(link.Protocol.SWD)
                if reset:
                    reset = False
                    try:
                        link.target_reset()
                    except Exception as e:
                        raise ConnectionError("Mini не подтвердил сброс NRST") from e
                    sleep(0.1)
                _power_up(link)
                link.open_ap(0)
                cpuid = int.from_bytes(self.read(0xE000ED00, 4), "little")
                if cpuid >> 24 != 0x41:
                    raise ValueError("Нет корректного CPUID Cortex-M")
                self.hz = rate
                return
            except ConnectionError:
                raise
            except Exception as e:
                if rate == rates[-1]:
                    raise RuntimeError(f"Mini не установил связь SWD • {e}") from e

    def read(self, address: int, size: int) -> bytes:
        link = self._link
        if link is None:
            raise ConnectionError("ST-LINK не подключён.")
        if address < 0 or size <= 0 or address + size > 1 << 32:
            raise ValueError("Недопустимый адрес или размер чтения.")
        # Preserve native register widths and never over-read nearby memory.
        if (address | size) & 1:
            reader = link.read_mem8
        elif (address | size) & 2:
            reader = link.read_mem16
        else:
            reader = link.read_mem32
        data = bytes(reader(address, size, 0, 0))
        if len(data) != size:
            raise IOError(f"Неполное чтение по адресу 0x{address:08X}.")
        return data

    def write_debug(self, address, value):
        self._link.write_mem32(address, list(value.to_bytes(4, "little")), 0, 0)

    def close(self) -> None:
        device, link = self._device, self._link
        self._device = self._link = None
        if link is not None:
            try:
                link.close()
            finally:
                # An unplug during enter_idle() may leave the USB claim open.
                if device.is_open:
                    device.close()
