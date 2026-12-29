#!/usr/bin/env python3
"""Собирает статическую версию Night City Cloud для GitHub Pages.

Результат — самодостаточный каталог (HTML/JS/CSS/шрифты/карта/данные), в котором
/api/* обслуживает web/static-api.js в браузере (localStorage + прямой вызов
OpenAI-совместимого endpoint, если игрок ввёл ключ в «Настройка → ИИ-мастер»).

Использование: python3 tools/build_pages.py [выходной_каталог]
По умолчанию: ../pages-build (рядом с app/).
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DATA = ROOT / "data"
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else (ROOT.parent / "pages-build")
CAMPAIGNS = ["jacket", "karaoke-night", "nothing-to-wear"]


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    html = (WEB / "solo.html").read_text(encoding="utf-8")
    marker = '<script defer src="./solo.js"></script>'
    if marker not in html:
        raise SystemExit("build_pages: в web/solo.html не найден тег solo.js")
    html = html.replace(marker, '<script defer src="./static-api.js"></script>\n  ' + marker, 1)
    (OUT / "index.html").write_text(html, encoding="utf-8")

    for name in ("solo.js", "kuznitsa-loader.js", "night-city-ui.css", "static-api.js"):
        shutil.copy2(WEB / name, OUT / name)
    shutil.copytree(WEB / "fonts", OUT / "fonts")
    shutil.copytree(WEB / "map", OUT / "map")
    shutil.copytree(WEB / "kuznitsa", OUT / "kuznitsa")

    data_out = OUT / "data"
    data_out.mkdir()
    campaigns = []
    for name in CAMPAIGNS:
        campaigns.append(json.loads((DATA / "campaigns" / f"{name}.json").read_text(encoding="utf-8")))
    (data_out / "campaigns.json").write_text(json.dumps(campaigns, ensure_ascii=False), encoding="utf-8")
    for name in ("skill_catalog.json", "character_presets.json", "rules_digest.json"):
        shutil.copy2(DATA / name, data_out / name)

    sys.path.insert(0, str(ROOT))
    import server  # noqa: E402  (читает data/ и кампании; нужен только для текста системного промпта)
    prompt = server.OpenAICompatibleGM._system_prompt()
    (OUT / "static-system-prompt.txt").write_text(prompt, encoding="utf-8")

    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    total = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    files = sum(1 for p in OUT.rglob("*") if p.is_file())
    print(f"built {OUT}: {files} файлов, {total / 1e6:.1f} МБ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
