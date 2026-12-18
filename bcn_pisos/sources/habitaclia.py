"""Habitaclia: reads the JSON embedded in its search pages (since 2026 the site shares
Fotocasa's platform), with the result cards as a fallback."""
from __future__ import annotations

import json
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import clean, detect_features, guess_district, parse_cards, parse_jsonld, to_float

NAME = "habitaclia"
BASE = "https://www.habitaclia.com"
PAYS = "es"
CHEMIN = "barcelona-provincia/barcelona-capital"   # the city in the address (config `chemin`)
SEARCH = BASE + f"/alquiler/viviendas/{CHEMIN}/s"

CARD_SELECTORS = ["article.js-list-item", "article[data-id]", "article.list-item", "article"]

# Habitaclia's feature codes -> the dashboard's names
_FEATURES = {"ELEVATOR": "ascenseur", "TERRACE": "terrasse", "BALCONY": "balcon",
             "FURNISHED": "meublé", "AIR_CONDITIONER": "climatisation",
             "PRIVATE_PARKING": "parking", "PETS_ALLOWED": "animaux acceptés"}


def search_url(crit: dict, page: int, chemin: str | None = None) -> str:
    q = {}
    if crit.get("prix_max"):
        q["maxPrice"] = int(crit["prix_max"])
    if crit.get("prix_min"):
        q["minPrice"] = int(crit["prix_min"])
    if crit.get("surface_min"):
        q["minSurface"] = int(crit["surface_min"])
    if crit.get("chambres_min"):
        q["minRooms"] = int(crit["chambres_min"])
    search = BASE + f"/alquiler/viviendas/{chemin}/s" if chemin else SEARCH
    path = search if page == 1 else f"{search}/{page}"
    return path + ("?" + urlencode(q) if q else "")


_PROPS_RE = re.compile(r'window\.__INITIAL_PROPS__\s*=\s*JSON\.parse\("(.*?)"\)\s*;?\s*</script>', re.S)


def _props(html: str):
    m = _PROPS_RE.search(html)
    if m:
        return json.loads(json.loads(f'"{m.group(1)}"'))
    tag = BeautifulSoup(html, "lxml").find("script", id="__initial_props__")
    return json.loads(tag.string) if tag and tag.string else None


def _items(props) -> list[dict]:
    try:
        items = props["initialSearchResultsPage"]["initialSearchContext"]["results"]["items"]
        return items if isinstance(items, list) else []
    except (KeyError, TypeError):
        return []


def to_listing(it: dict) -> Listing | None:
    rid = it.get("id")
    path = it.get("navigationUrl") or (it.get("urls") or {}).get("canonical")
    if not rid or not path:
        return None
    summary = it.get("summary") or {}
    prop = it.get("property") or {}
    loc = summary.get("location") or {}
    coords = loc.get("coordinates") or {}
    title = clean(summary.get("title"))
    desc = clean(summary.get("description"))
    m = re.search(r".*\ben (.+?), Barcelona\s*$", title)   # last " en ": "Piso en alquiler en Gràcia, …"
    barri = clean(m.group(1)) if m else ""
    street = re.sub(r"\s+Barcelona$", "", clean((loc.get("address") or {}).get("streetName")))
    zone = clean(loc.get("displayZoneLine"))
    images = (summary.get("multimedia") or {}).get("images") or []
    has = (prop.get("features") or {}).get("has") or []
    feats = detect_features(desc)
    feats += [f for code, f in _FEATURES.items() if code in has and f not in feats]
    price = (it.get("transaction") or {}).get("price") or {}
    seasonal = ("IS_TEMPORARY" in (prop.get("dynamicFeatures") or [])
                or "TEMPORADA" in str(it.get("reference") or "").upper())
    return Listing(
        source=NAME,
        source_id=str(rid),
        url=BASE + path if path.startswith("/") else path,
        title=title,
        price=None if price.get("hidden") else to_float(price.get("amount")),
        size=to_float(prop.get("builtSurface")),
        rooms=int(prop["rooms"]) if to_float(prop.get("rooms")) is not None else None,
        bathrooms=int(prop["bathrooms"]) if to_float(prop.get("bathrooms")) is not None else None,
        floor=str(prop["floor"]) if prop.get("floor") is not None else None,
        address=", ".join(x for x in (street, loc.get("postalCode")) if x),
        neighborhood=barri,
        district=guess_district(zone, barri, path.replace("-", " ")),
        lat=to_float(coords.get("latitude")),
        lon=to_float(coords.get("longitude")),
        image=next((i.get("url") for i in images if isinstance(i, dict) and i.get("url")), ""),
        description=desc,
        features=feats,
        seasonal=seasonal,
    )


def parse_page(html: str) -> list[Listing]:
    try:
        items = [l for l in (to_listing(i) for i in _items(_props(html))) if l]
        if items:
            return items
    except (json.JSONDecodeError, ValueError):
        pass
    items = parse_cards(html, BASE, NAME, CARD_SELECTORS, link_filter=r"\.htm|/d$")
    return items or parse_jsonld(html, BASE, NAME)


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
