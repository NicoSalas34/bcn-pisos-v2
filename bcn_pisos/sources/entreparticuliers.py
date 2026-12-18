"""Entreparticuliers (France): private owners only. Reads the result cards (newest first)."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import clean, detect_features, normalize, parse_price, parse_size
from ..villes import district_for

NAME = "entreparticuliers"
PAYS = "fr"
BASE = "https://www.entreparticuliers.com"
TRI_DATE = True


def search_url(ville: dict, page: int, chemin: str | None = None) -> str:
    """e.g. /annonces-immobilieres/location/appartement/montpellier-34000, then ?page=2..."""
    if not chemin:
        nom = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
        chemin = f"{nom}-{ville.get('code_postal') or ''}".strip("-")
    url = f"{BASE}/annonces-immobilieres/location/appartement/{chemin}"
    return url if page == 1 else f"{url}?page={page}"


def _rooms(text: str) -> int | None:
    t = normalize(text)
    if "studio" in t:
        return 0
    m = re.search(r"(\d+)\s*piece", t)
    return max(0, int(m.group(1)) - 1) if m else None


def parse_page(html: str, ville: dict) -> list[Listing]:
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for art in soup.find_all("article"):
        link = art.select_one("a[href*='/ref-']")
        if not link:
            continue
        m = re.search(r"/ref-(\d+)", link["href"])
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        title = clean(link.get("aria-label") or link.get_text(" ", strip=True))
        text = clean(art.get_text(" ", strip=True))
        pm = re.search(r"(\d[\d\s\u202f\u00a0.]*)\s*€\s*/\s*mois", text)
        img = art.select_one("img[src]")
        place = next((clean(x.get_text(" ", strip=True)) for x in art.find_all(string=re.compile(r"\(\d{2}\)"))), "")
        out.append(Listing(
            source=NAME, source_id=m.group(1), url=url, title=title,
            price=parse_price(pm.group(0)) if pm else None, size=parse_size(title),
            rooms=_rooms(title), address=place, district=district_for(ville, title),
            image=img["src"] if img else "", features=detect_features(title),
        ))
    return out


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"][NAME]
    out: list[Listing] = []
    for page in range(1, int(scfg.get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        html = session.get_html(search_url(cfg["ville"], page, scfg.get("chemin")), label=f"{NAME}-{page}")
        items = parse_page(html, cfg["ville"]) if html else []
        if not items:
            break
        out += items
    return out
