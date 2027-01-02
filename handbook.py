"""Generate one self-contained offline guide from the repository documentation."""

import base64
from pathlib import Path
import re
import sys


def render(root):
    import markdown

    docs = root / "docs"
    source = (docs / "GUIDE.md").read_text(encoding="utf-8")

    def picture(match):
        path = docs / match[1]
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        return f'src="data:image/png;base64,{data}"'

    body = markdown.markdown(source, extensions=["tables", "fenced_code", "sane_lists"])
    body = re.sub(r'src="(guide/[^"]+\.png)"', picture, body)
    body = re.sub(
        r'href="(?!#|https?://)([^"]+)"',
        lambda m: (
            'href="https://github.com/WaRaGiSmYnIcKnAmE/ProbeView/blob/main/'
            + (docs / m[1]).resolve().relative_to(root.resolve()).as_posix()
            + '"'
        ),
        body,
    )
    return (
        """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ProbeView · Руководство</title><style>
:root{color-scheme:light dark;--ink:#172e42;--paper:#f8fafc;--accent:#007568;--panel:#e6eef4}
@media(prefers-color-scheme:dark){:root{--ink:#e4edf5;--paper:#0e151f;--accent:#51decc;--panel:#1c2938}}
body{margin:auto;max-width:880px;padding:2rem 5% 7rem;font:17px/1.62 system-ui,sans-serif;background:var(--paper);color:var(--ink);overflow-wrap:anywhere}
header{letter-spacing:.12em;font-weight:700;color:var(--accent);border-bottom:2px solid;padding:1em 0}
a{color:var(--accent);text-underline-offset:.18em}
h1,h2,h3{line-height:1.22;text-wrap:balance}
h2{margin-top:2.5rem;padding-top:1.4rem;border-top:1px solid var(--accent)}
li{margin:.35em 0}code,pre,th{background:var(--panel)}pre{padding:1em;overflow:auto}code{padding:.12em .25em;border-radius:.25em}
table{width:100%;border-collapse:collapse;font-size:.94em}
td,th{text-align:left;padding:.6em;border-bottom:1px solid #8997a5}
img{display:block;max-width:100%;margin:1.5rem auto;border-radius:.5rem}nav{position:fixed;bottom:1rem;right:1rem;background:var(--panel);border-radius:.5em;padding:.6em}
@media print{body{font-size:11pt}nav{display:none}h2,h3{break-after:avoid}img,tr{break-inside:avoid}pre{white-space:pre-wrap}}
</style><body><header id="top">PROBEVIEW　 /　 РУКОВОДСТВО</header><nav><a href="#top">↑ К началу</a></nav>"""
        + body
        + "</body></html>"
    )


def open_guide(parent):
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtCore import QUrl, QStandardPaths

    try:
        if getattr(sys, "frozen", False):
            path = Path(sys._MEIPASS) / "ProbeView.html"
        else:
            path = (
                Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))
                / "ProbeView.html"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(Path(__file__).resolve().parent), encoding="utf-8")
        if not path.is_file() or not QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(path))
        ):
            raise OSError("Откройте ProbeView.html из архива вручную")
    except OSError as error:
        parent.status.setText(str(error))
