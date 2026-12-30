"""Read the probe version over USB without attaching to the MCU."""

import io
import re
import ssl
import urllib.request
from probe import _discover

BULLETIN = "https://www.st.com/resource/en/release_note/DM00107009-.pdf"
DOWNLOAD = "https://www.st.com/en/development-tools/stsw-link007.html"
OFFLINE = {
    "V2": "V2J49S7",
    "V2-1": "V2J49M36",
    "V3": "V3J18M12",
    "V3SET": "V3J18M12B7S1",
    "V3PWR": "V4J8B4P6",
}


def installed(profile):
    from pyocd.probe.stlink.constants import Commands

    device, _ = _discover(profile, None)
    device.open()
    try:
        version = int.from_bytes(
            bytes(device.transfer([Commands.GET_VERSION], readSize=6)[:2]), "big"
        )
        major = version >> 12
        if major == 2:
            family = device.version_name
            if family not in ("V2", "V2-1"):
                raise ValueError("Неизвестная модель V2")
            j, other = (version >> 6) & 63, version & 63
            if family == "V2-1" and not j:
                return family, f"V2M{other}"
            return family, f"V2J{j}{'S' if family == 'V2' else 'M'}{other}"
        if major >= 3:
            hw, s, j, m, b, p = device.transfer(
                [Commands.GET_VERSION_EXT], readSize=12
            )[:6]
            family = "V3PWR" if hw == 4 else ("V3SET" if b else "V3")
            if hw not in (3, 4):
                raise ValueError("Неизвестная модель")
            return family, f"V{hw}J{j}" + "".join(
                f"{key}{v}" for key, v in zip("MBPS", (m, b, p, s)) if v
            )
        raise ValueError("Неизвестный ответ ST-LINK")
    finally:
        device.close()


def parse_release(pdf):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    revision = int(
        re.search(r"RN0093\s*-\s*Rev\s+(\d+)", reader.pages[0].extract_text()).group(1)
    )
    if revision < 40:
        raise ValueError("Старая редакция RN0093")
    text = " ".join(reader.pages[2].extract_text().split())
    versions = {}
    for v in re.findall(r"version (V[234]J[0-9SMBP]+)", text):
        family = (
            ("V2-1" if "M" in v else "V2")
            if v.startswith("V2")
            else ("V3PWR" if v.startswith("V4") else ("V3SET" if "B" in v else "V3"))
        )
        versions.setdefault(family, v)
    if versions.keys() != OFFLINE.keys():
        raise ValueError("Новый формат RN0093")
    return versions, revision


def catalog():
    import certifi

    ctx = ssl.create_default_context()
    ctx.load_verify_locations(certifi.where())
    with urllib.request.urlopen(BULLETIN, timeout=7, context=ctx) as res:
        data = res.read(4_000_001)
        if len(data) > 4_000_000:
            raise ValueError("Слишком большой файл")
    return parse_release(data)


def check(profile):
    try:
        family, current = installed(profile)
    except Exception as e:
        family, current = None, str(e)
    try:
        versions, rev = catalog()
        source = f"ST • RN0093 Rev {rev} • онлайн"
    except Exception:
        versions = OFFLINE
        source = "Офлайн • RN0093 Rev 40 • актуальность не подтверждена"
    if not family:
        names = {"mini": "V2", "V2": "V2", "V2-1": "V2-1", "V3": "V3"}
        return f"{current}\n\n{source}\n" + "\n".join(
            f"{k}    {v}"
            for k, v in versions.items()
            if profile == "auto"
            or k == names.get(profile)
            or (profile == "V3" and k.startswith("V3"))
        )
    target = versions[family]
    if profile == "mini":
        status = "Для клона совместимость официальной прошивки не подтверждена."
    elif current == target:
        status = "Версии совпадают."
    elif "J" not in current:
        status = "Режим без SWD. Проверьте вариант прошивки в STLinkUpgrade."
    else:

        def parts(v):
            return tuple(int(n) for n in re.findall(r"\d+", v))

        status = (
            "Доступна более новая версия по справочнику."
            if parts(current) < parts(target)
            else "Версии различаются. Проверьте вариант в STLinkUpgrade."
        )
    return f"ST-Link {family}\nУстановлена    {current}\nВ бюллетене ST    {target}\n{source}\n\n{status}"
