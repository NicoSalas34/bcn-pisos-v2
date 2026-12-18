"""ParuVendu (France): agencies and private owners. Reads the result cards, newest first, with
the rent cap in the address."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import clean, detect_features, normalize, parse_price, parse_size
from ..villes import district_for

NAME = "paruvendu"
PAYS = "fr"
BASE = "https://www.paruvendu.fr"
TRI_DATE = True


def search_url(crit: dict, ville: dict, page: int, chemin: str | None = None) -> str:
    lo = chemin or str(ville.get("code_postal") or "34000")
    url = (f"{BASE}/immobilier/annonceimmofo/liste/listeAnnonces?tt=5&tbApp=1&lo={lo}"
           "&ddlTri=dateMiseAJour&ddlOrd=desc")
    if crit.get("prix_max"):
        url += f"&px1={int(crit['prix_max'])}"
    return url if page == 1 else f"{url}&p={page}"


def _rooms(text: str) -> int | None:
    t = normalize(text)
    if "studio" in t:
        return 0
    m = re.search(r"(\d+)\s*piece", t) or re.search(r"\b[tf](\d)\b", t)
    return max(0, int(m.group(1)) - 1) if m else None


def parse_page(html: str, ville: dict) -> list[Listing]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for card in soup.select("div.blocAnnonce[data-id]"):
        link = card.select_one("a[href*='/immobilier/location/']")
        if not link:
            continue
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        title = clean(link.get("title") or "")
        text = clean(card.get_text(" ", strip=True))
        pe = card.select_one("div.encoded-lnk > div")    # the price block ("963 € CC*")
        price = parse_price(pe.get_text(" ", strip=True)) if pe else None
        img = ""
        sm = re.search(r"imageElement\.src\s*=\s*'([^']+)'", str(card))
        if sm:
            img = sm.group(1)
        else:
            for i in card.select("img[src]"):
                if "transparent" not in i["src"] and "novisu" not in i["src"]:
                    img = i["src"]
                    break
        desc = ""
        for p in card.select("p, div"):
            t = clean(p.get_text(" ", strip=True))
            if len(t) > 80 and "DPE" not in t[:40]:
                desc = t
        out.append(Listing(
            source=NAME, source_id=card["data-id"], url=url, title=title or text[:80], price=price,
            size=parse_size(title) or parse_size(text), rooms=_rooms(title or text),
            district=district_for(ville, title, desc), image=img, description=desc,
            features=detect_features(f"{title} {desc}"),
        ))
    return out


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"][NAME]
    out: list[Listing] = []
    for page in range(1, int(scfg.get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        html = session.get_html(search_url(cfg["recherche"], cfg["ville"], page, scfg.get("chemin")),
                                label=f"{NAME}-{page}")
        items = parse_page(html, cfg["ville"]) if html else []
        if not items:
            break
        out += items
    return out
