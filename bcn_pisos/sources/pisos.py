"""Pisos.com: parses the search result cards, then the own page of new listings (the cards
cut the description after ~130 characters)."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import clean, parse_cards, parse_jsonld

NAME = "pisos"
BASE = "https://www.pisos.com"
PAYS = "es"
CHEMIN = "barcelona_capital"          # the city in the address (config `chemin`)
SEARCH = BASE + f"/alquiler/pisos-{CHEMIN}/"

CARD_SELECTORS = ["div.ad-preview", "div[data-lnk-href]", "div.row[data-id]", "article"]


TRI_DATE = True     # results newest first: the first page holds the new listings


def search_url(crit: dict, page: int, chemin: str | None = None) -> str:
    # "/hasta-1000/" keeps listings up to about +10 % (1100 €): the criteria filter the rest.
    search = BASE + f"/alquiler/pisos-{chemin}/" if chemin else SEARCH
    base = f"{search}hasta-{int(crit['prix_max'])}/" if crit.get("prix_max") else search
    base += "fecharecientedesde-desc/"     # newest first
    return base if page == 1 else f"{base}{page}/"


# Ad URLs end in "-61670980416_101800/": the listing number, then a suffix shared by many
# listings. The generic "last long number" rule would keep only the suffix, and the
# de-duplication would then merge unrelated flats.
_AD_ID = re.compile(r"-(\d{5,}_\d+)/?(?:[?#].*)?$")


def parse_page(html: str) -> list[Listing]:
    items = parse_cards(html, BASE, NAME, CARD_SELECTORS, link_filter=r"/alquilar/")
    items = items or parse_jsonld(html, BASE, NAME)
    for l in items:
        m = _AD_ID.search(l.url)
        if m:
            l.source_id = m.group(1)
    return items


def fetch(cfg: dict, session, **_) -> list[Listing]:
    out: list[Listing] = []
    for page in range(1, int(cfg["sources"][NAME].get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        html = session.get_html(search_url(cfg["recherche"], page, cfg["sources"][NAME].get("chemin")), label=f"{NAME}-{page}")
        items = parse_page(html) if html else []
        if not items:
            break
        out += items
    return out


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and the facts list ("Superficie construida: 25 m²"…) of one listing page."""
    soup = BeautifulSoup(html, "lxml")
    box = soup.select_one(".description__content") or soup.select_one(".description")
    desc = box.get_text("\n", strip=True) if box else ""
    fiche = [clean(li.get_text(" ", strip=True)) for li in soup.select(".features__feature")]
    return desc[:8000], [f for f in fiche if f][:40]


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of listings seen only on results pages (their text is cut there)."""
    from ..models import SourceBlocked
    n = 0
    for uid, _, url in store.missing_details(NAME, limit):
        try:
            html = session.get_html(url, label=f"{NAME}-fiche") if url else ""
        except SourceBlocked:
            break
        except Exception:      # network trouble: try again at the next search
            continue
        desc, fiche = parse_detail(html) if html else ("", [])
        store.save_details(uid, desc, fiche)   # saved even when empty (listing gone): not read again
        n += bool(desc)
    return n
