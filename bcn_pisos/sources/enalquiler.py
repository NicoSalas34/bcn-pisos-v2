"""Enalquiler (Spain): a rentals-only portal. Reads the result cards, newest first, with the
rent cap in the address (the cards carry most of the description)."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import clean, detect_features, normalize, parse_size
from ..villes import district_for

NAME = "enalquiler"
PAYS = "es"
BASE = "https://www.enalquiler.com"
CHEMIN = "barcelona-9-2-0-4596"      # the city in the address (config `chemin`): <nom>-<ids>
TRI_DATE = True


def search_url(crit: dict, page: int, chemin: str | None = None) -> str:
    chemin = chemin or CHEMIN
    if page == 1:
        url = f"{BASE}/alquiler-pisos-{chemin}.html"
    else:   # page 2+: /alquiler-pisos-barcelona_9_4596_2/2 for barcelona-9-2-0-4596
        nom, a, b, _, c = chemin.rsplit("-", 4)
        url = f"{BASE}/alquiler-pisos-{nom}_{a}_{c}_{b}/{page}"
    q = "order_field=1"                     # newest first
    if crit.get("prix_max"):
        q += f"&precio_max={int(crit['prix_max'])}"
    return f"{url}?{q}"


def _price(text: str) -> float | None:
    """"1.000€" (the € often garbled by the page's encoding): the number, dots as thousands."""
    m = re.search(r"\d[\d.]*", text)
    return float(m.group(0).replace(".", "")) if m else None


def _rooms(text: str) -> int | None:
    t = normalize(text)
    if "estudio" in t or "loft" in t:
        return 0
    m = re.search(r"(\d+)\s*hab", t)
    return int(m.group(1)) if m else None


def parse_page(html: str, ville: dict) -> list[Listing]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for card in soup.select("li.propertyCard"):
        link = card.select_one("a.propertyCard__description--title[href]")
        if not link:
            continue
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        m = re.search(r"_(\d+)\.html", url)
        if not m:
            continue
        title = clean(link.get("title") or link.get_text(" ", strip=True))
        details = [clean(li.get_text(" ", strip=True)) for li in card.select(".propertyCard__details li")]
        price_el = card.select_one(".propertyCard__price--value")
        desc_el = card.select_one(".propertyCard__description--txt")
        desc = clean(desc_el.get_text(" ", strip=True)) if desc_el else ""
        img = card.select_one("img[srcset], img[src]")
        src = (img.get("srcset") or img.get("src") or "").split(" ")[0] if img else ""
        out.append(Listing(
            source=NAME, source_id=m.group(1), url=url, title=title,
            price=_price(price_el.get_text(" ", strip=True)) if price_el else None,
            size=next((parse_size(d.replace("m 2", "m²")) for d in details if re.search(r"\d\s*m", d)), None),
            rooms=_rooms(" ".join(details) + " " + title),
            district=district_for(ville, title, desc), image=src, description=desc,
            features=detect_features(f"{title} {desc}"),
        ))
    return out


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"][NAME]
    out: list[Listing] = []
    for page in range(1, int(scfg.get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        html = session.get_html(search_url(cfg["recherche"], page, scfg.get("chemin")), label=f"{NAME}-{page}")
        items = parse_page(html, cfg["ville"]) if html else []
        if not items:
            break
        out += items
    return out
