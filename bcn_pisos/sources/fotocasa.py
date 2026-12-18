"""Fotocasa: reads the JSON the site embeds in its search pages."""
from __future__ import annotations

import json
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import (clean, detect_features, guess_district, parse_cards, parse_floor,
                       parse_jsonld, parse_price, to_float)

NAME = "fotocasa"
BASE = "https://www.fotocasa.es"
PAYS = "es"
CHEMIN = "barcelona-capital/todas-las-zonas"     # the city in the address (config `chemin`)
SEARCH = BASE + f"/es/alquiler/viviendas/{CHEMIN}/l"


TRI_DATE = True     # results newest first (sortType): the first page holds the new listings


def search_url(crit: dict, page: int, chemin: str | None = None) -> str:
    q = {}
    if crit.get("prix_max"):
        q["maxPrice"] = crit["prix_max"]
    if crit.get("prix_min"):
        q["minPrice"] = crit["prix_min"]
    if crit.get("chambres_min"):
        q["minRooms"] = crit["chambres_min"]
    if crit.get("surface_min"):
        q["minSurface"] = crit["surface_min"]
    q["sortType"] = "publicationDate"      # newest first
    search = BASE + f"/es/alquiler/viviendas/{chemin}/l" if chemin else SEARCH
    path = search if page == 1 else f"{search}/{page}"
    return path + "?" + urlencode(q)


_PROPS_RE = re.compile(r'window\.__INITIAL_PROPS__\s*=\s*JSON\.parse\("(.*?)"\)\s*;?\s*</script>', re.S)


def _looks_like_estates(v) -> bool:
    return (isinstance(v, list) and bool(v) and isinstance(v[0], dict) and "id" in v[0]
            and any(k in v[0] for k in ("price", "rawPrice", "transactions")))


def _price(v) -> float | None:
    """Raw number (850) or formatted text ("1.350 €"), as Fotocasa now gives in `realEstates`."""
    if isinstance(v, list):
        v = v[0] if v else None
    return to_float(v) if not isinstance(v, str) else (to_float(v) or parse_price(v))


def _find_real_estates(obj):
    """Listing array. Since 2026, `resultsV2.items` holds raw values while the older
    `realEstates`, still present alongside it, holds formatted text: prefer the former."""
    try:
        items = obj["initialSearch"]["result"]["resultsV2"]["items"]
        if _looks_like_estates(items):
            return items
    except (KeyError, TypeError):
        pass
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("realEstates", "items") and _looks_like_estates(v):
                return v
            found = _find_real_estates(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_real_estates(v)
            if found:
                return found
    return None


def _features(re_: dict) -> dict:
    feats = {}
    for f in re_.get("features") or []:
        if isinstance(f, dict) and "key" in f:
            val = f.get("value")
            feats[f["key"]] = val[0] if isinstance(val, list) and val else val
    return feats


def _flatten_address(addr) -> str:
    if isinstance(addr, str):
        return addr
    if not isinstance(addr, dict):
        return ""
    parts = []
    for key in ("ubication", "street", "location", "neighborhood", "municipality", "district"):
        v = addr.get(key)
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, dict):
            parts += [str(x) for k, x in v.items() if isinstance(x, str) and "level" in k.lower()]
    parts = [p for p in parts if p and not re.search(r"zona de|^barcelona( capital)?$", p, re.I)]
    return clean(", ".join(dict.fromkeys(parts)))


def to_listing(re_: dict) -> Listing | None:
    rid = re_.get("id") or re_.get("realEstateId")
    if not rid:
        return None
    detail = re_.get("detail")
    path = re_.get("detailUrl") or (
        (detail.get("es") or detail.get("es-ES")) if isinstance(detail, dict) else detail)
    url = (BASE + path) if path and path.startswith("/") else (path or f"{BASE}/es/alquiler/vivienda/barcelona-capital/{rid}/d")

    price = None
    tx = re_.get("transactions") or []
    if tx and isinstance(tx[0], dict):
        price = _price(tx[0].get("value"))
    price = price or _price(re_.get("rawPrice")) or _price(re_.get("price"))

    feats = _features(re_)
    addr = re_.get("address") or {}
    coords = re_.get("coordinates") or (addr.get("coordinates") if isinstance(addr, dict) else None) or {}
    addr_txt = _flatten_address(addr)
    desc = clean(re_.get("description"))
    images = re_.get("multimedia") or []
    image = next((m.get("src") or m.get("url") for m in images if isinstance(m, dict)
                  and (m.get("src") or m.get("url"))), "")
    building = (re_.get("buildingType") or re_.get("typeId") or "Vivienda")
    title = clean(f"{str(building).capitalize()} en {addr_txt}") if addr_txt else "Vivienda en Barcelona"
    extra = " ".join(str(k) for k, v in feats.items() if v is True or v == 1)

    return Listing(
        source=NAME,
        source_id=str(rid),
        url=url,
        title=title,
        price=price,
        size=to_float(feats.get("surface")),
        rooms=int(feats["rooms"]) if to_float(feats.get("rooms")) is not None else None,
        bathrooms=int(feats["bathrooms"]) if to_float(feats.get("bathrooms")) is not None else None,
        floor=str(feats["floor"]) if feats.get("floor") is not None else parse_floor(desc),
        address=addr_txt,
        district=guess_district(addr_txt),
        lat=to_float(coords.get("latitude", coords.get("lat"))),
        lon=to_float(coords.get("longitude", coords.get("lng"))),
        image=image,
        description=desc,
        features=detect_features(f"{desc} {extra}"),
        published=str(re_.get("publicationDate") or re_.get("dateOriginal")
                      or (re_.get("date") if isinstance(re_.get("date"), str) else "") or ""),
        seasonal=bool(re_.get("isTemporaryRental")),
    )


def _initial_props(html: str):
    """Since 2026 the JSON sits in <script id="__initial_props__">; before, in a JSON.parse("...")."""
    tag = BeautifulSoup(html, "lxml").find("script", id="__initial_props__")
    if tag and tag.string:
        return json.loads(tag.string)
    m = _PROPS_RE.search(html)
    return json.loads(json.loads(f'"{m.group(1)}"')) if m else None


def parse_page(html: str) -> list[Listing]:
    if "__INITIAL_PROPS__" in html or "__initial_props__" in html:
        try:
            props = _initial_props(html)
            estates = _find_real_estates(props) or []
            items = [l for l in (to_listing(e) for e in estates) if l]
            if items:
                return items
        except (json.JSONDecodeError, ValueError):
            pass
    items = parse_jsonld(html, BASE, NAME)
    if items:
        return items
    return parse_cards(html, BASE, NAME, ["article.re-CardPackPremium", "article[class*=Card]", "article"],
                       link_filter=r"/alquiler/vivienda/")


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
