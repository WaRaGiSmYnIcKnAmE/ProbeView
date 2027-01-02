from pathlib import Path
import re
from handbook import render


def test_offline_guide():
    page = render(Path(__file__).parent.resolve())
    assert page.count('src="data:image/png;base64,') >= 11
    assert all(
        src.startswith("data:") for src in re.findall(r'<img [^>]*src="([^"]+)"', page)
    )
    assert set(re.findall(r'href="#([^"]+)"', page)) <= set(
        re.findall(r'id="([^"]+)"', page)
    )
    assert "Сверить Flash" in page and "Автоустановка" in page
