"""LocService (France): mostly private owners. Reads the result cards, then the own page of
new listings (full description, charges, deposit, energy rating, furnished or not)."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, normalize, parse_price, parse_size
from ..villes import district_for

NAME = "locservice"
PAYS = "fr"
BASE = "https://www.locservice.fr"


def search_url(ville: dict, page: int, chemin: str | None = None) -> str:
    """e.g. /herault-34/location-appartement-montpellier.html, then -p2.html..."""
    if not chemin:
        name = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
        chemin = f"{ville.get('departement') or _DEPARTEMENTS.get(str(ville.get('code_postal', ''))[:2], '')}/location-appartement-{name}"
    return f"{BASE}/{chemin.strip('/')}" + (".html" if page == 1 else f"-p{page}.html")


_DEPARTEMENTS = {"34": "herault-34", "13": "bouches-du-rhone-13", "31": "haute-garonne-31",
                 "33": "gironde-33", "69": "rhone-69", "75": "paris-75", "44": "loire-atlantique-44",
                 "67": "bas-rhin-67", "06": "alpes-maritimes-06", "59": "nord-59", "35": "ille-et-vilaine-35",
                 "30": "gard-30", "38": "isere-38", "66": "pyrenees-orientales-66", "11": "aude-11"}


def _rooms(title: str) -> int | None:
    t = normalize(title)
    if "studio" in t:
        return 0
    m = re.search(r"\b[tf](\d)\b", t) or re.search(r"(\d)\s*pieces?", t)
    return max(0, int(m.group(1)) - 1) if m else None


def parse_page(html: str, ville: dict) -> list[Listing]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for art in soup.find_all("article"):
        link = art.select_one(".accommodation-ad-title a[href]")
        if not link:
            continue
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        m = re.search(r"/(\d+)/?$", url)
        if not m:
            continue
        title = clean(link.get_text(" ", strip=True))
        chars = [clean(li.get_text(" ", strip=True)) for li in art.select(".accommodation-ad-characteristic")]
        price = next((parse_price(c) for c in chars if "€" in c), None)
        size = next((parse_size(c) for c in chars if "m²" in c or "m2" in c), None)
        place = next((c for c in chars if re.search(r"\(\d{5}\)", c)), "")
        desc_el = art.select_one(".accommodation-ad-description")
        desc = clean(desc_el.get_text(" ", strip=True)) if desc_el else ""
        img = art.select_one("img[src]")
        out.append(Listing(
            source=NAME, source_id=m.group(1), url=url, title=title, price=price, size=size,
            rooms=_rooms(title), address=place, district=district_for(ville, desc),
            image=img["src"] if img else "", description=desc,
            features=detect_features(f"{title} {desc}"),
        ))
    return out


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and facts of one listing page."""
    soup = BeautifulSoup(html, "lxml")
    box = soup.select_one(".description-content")
    desc = box.get_text("\n", strip=True) if box else ""
    lines = [l.strip() for l in soup.get_text("\n", strip=True).splitlines() if l.strip()]
    fiche = []

    def after(label: str, pattern: str = r".+") -> str:
        for i, l in enumerate(lines[:-1]):
            if l.lower().startswith(label.lower()):
                for nxt in lines[i + 1:i + 4]:
                    if nxt != "?" and re.fullmatch(pattern, nxt):
                        return nxt
        return ""
    for label, name in (("Charges locatives", "Charges"), ("Montant du dépôt de garantie", "Dépôt de garantie")):
        v = after(label, r".*\d.*€.*")
        if v:
            fiche.append(f"{name} : {v}")
    dpe = after("(DPE)", r"[A-G]")
    if dpe:
        fiche.append(f"DPE : {dpe}")
    ges = after("(GES)", r"[A-G]")
    if ges:
        fiche.append(f"GES : {ges}")
    for l in lines:
        if re.fullmatch(r"(Non meublé|Meublé|Disponible.*|Particulier|Professionnel|\d+ pièces?|Étage.*)", l):
            if l not in fiche:
                fiche.append(l)
    if "Les + de cette location" in lines:
        i = lines.index("Les + de cette location")
        for l in lines[i + 1:i + 8]:
            if l.startswith("Découvrez") or len(l) > 40:
                break
            fiche.append(l)
    return desc[:8000], fiche[:30]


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


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of listings seen only on results pages (their text is cut there)."""
    n = 0
    for uid, _, url in store.missing_details(NAME, limit):
        try:
            html = session.get_html(url, label=f"{NAME}-fiche") if url else ""
        except SourceBlocked:
            break
        except Exception:
            continue
        desc, fiche = parse_detail(html) if html else ("", [])
        store.save_details(uid, desc, fiche)
        n += bool(desc)
    return n
