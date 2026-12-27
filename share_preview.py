"""Generate crawler-readable previews of public G2B notices."""
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

PUBLIC_SITE = "https://pumpit700.github.io/g2b-auto/"


def build_share_page(url, title, org, deadline, amount, directory=Path("share")):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in ("www.g2b.go.kr", "g2b.go.kr")
            or not parsed.path.startswith("/link/")):
        return ""
    # Stable URL per original notice. Keep prior public previews when the list rolls over.
    key = sha256(url.encode("utf-8")).hexdigest()[:32]
    relative = f"share/{key}.html"
    canonical = PUBLIC_SITE + relative
    desc = f"발주기관: {org} · 마감: {deadline} · 예산/추정가격: {amount}"
    t, d, u, c = map(lambda s: escape(str(s), quote=True), (title, desc, url, canonical))
    page = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t}</title><meta name="description" content="{d}">
<meta property="og:type" content="website">
<meta property="og:title" content="{t}">
<meta property="og:description" content="{d}">
<meta property="og:url" content="{c}">
<link rel="canonical" href="{c}">
<style>body{{font:16px/1.6 system-ui,sans-serif;max-width:40rem;margin:5vh auto;padding:1.25rem;color:#182435}}a{{display:inline-block;padding:12px 18px;background:#205594;color:white;text-decoration:none;border-radius:8px}}h1{{font-size:1.45rem;overflow-wrap:anywhere}}</style>
</head><body><h1>{t}</h1><p>{d}</p><p><a href="{u}" rel="noopener">나라장터 원본 공고 열기 →</a></p><small>공고의 최신 내용과 마감은 나라장터 원본에서 확인하세요.</small></body></html>
"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / f"{key}.html"
    if not output.exists() or output.read_text(encoding="utf-8") != page:
        output.write_text(page, encoding="utf-8")
    return relative
