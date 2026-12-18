"""Wallapop (Spain): many private owners. Reads the site's own public search API (the one its
web page calls, no account), newest first. Its distance filter is loose: listings are kept
only within the city's radius (`ville.rayon_km` around `ville.centre`), and only whole flats
or houses for rent (no rooms, garages, offices; no rentals by the day)."""
from __future__ import annotations

import math
import re
from datetime import datetime

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, normalize
from ..villes import district_for

NAME = "wallapop"
PAYS = "es"
API = "https://api.wallapop.com/api/v3/search"
TRI_DATE = True
# the API translates these values into the language asked: English asked, Spanish accepted too
TYPES = {"flat", "house", "piso", "casa"}
OPERATIONS = {"rent", "alquiler"}
_HEADERS = {"Accept": "application/json", "Accept-Language": "en-US,en;q=0.9", "X-Platform": "web", "X-DeviceOS": "0",
            "Origin": "https://es.wallapop.com", "Referer": "https://es.wallapop.com/"}
# a room in a shared flat, or a rental by the day/hour (not a home to live in)
_CHAMBRE = re.compile(r"\bhabitacion(es)?\b|\bhabitacio\b|\brooms?\b")
_PARTAGE = re.compile(r"\bcompart|por dias|por horas|por noches|\bcoliving\b")


def _km(a: float, b: float, c: float, d: float) -> float:
    p = math.radians
    h = math.sin(p(c - a) / 2) ** 2 + math.cos(p(a)) * math.cos(p(c)) * math.sin(p(d - b) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def params(crit: dict, ville: dict) -> dict:
    lat, lon = (ville.get("centre") or [41.3874, 2.1686])[:2]
    p = {"keywords": "piso", "category_id": 200, "operation": "rent", "latitude": lat, "longitude": lon,
         "distance": int(float(ville.get("rayon_km") or 10) * 1000), "order_by": "newest",
         "source": "search_box"}
    if crit.get("prix_max"):
        p["max_sale_price"] = int(crit["prix_max"])
    return p


def parse_items(items: list[dict], ville: dict) -> list[Listing]:
    lat0, lon0 = (ville.get("centre") or [41.3874, 2.1686])[:2]
    rayon = float(ville.get("rayon_km") or 10)
    out = []
    for it in items:
        ta = it.get("type_attributes") or {}
        loc = it.get("location") or {}
        price = (it.get("price") or {}).get("amount")
        if normalize(str(ta.get("operation"))) not in OPERATIONS or normalize(str(ta.get("type"))) not in TYPES \
                or not price:
            continue
        la, lo = loc.get("latitude"), loc.get("longitude")
        if la is None or lo is None or _km(lat0, lon0, la, lo) > rayon:
            continue
        title, desc = clean(it.get("title")), (it.get("description") or "").strip()
        t = normalize(title)
        if _CHAMBRE.search(t) and not re.search(r"\b(piso|apartamento|estudio|atico|duplex|loft)\b", t):
            continue
        if _PARTAGE.search(t) or re.search(r"por dias|por horas|por noches", normalize(desc[:600])):
            continue
        imgs = it.get("images") or []
        img = ((imgs[0].get("urls") or {}).get("big") or (imgs[0].get("urls") or {}).get("medium")) if imgs else ""
        created = it.get("created_at")
        out.append(Listing(
            source=NAME, source_id=str(it.get("id")), url=f"https://es.wallapop.com/item/{it.get('web_slug')}",
            title=title, price=float(price), size=ta.get("surface"), rooms=ta.get("rooms"),
            bathrooms=ta.get("bathrooms"), lat=la, lon=lo, address=clean(f"{loc.get('postal_code') or ''} {loc.get('city') or ''}"),
            district=district_for(ville, title, desc[:400]), image=img or "", description=desc[:8000],
            features=detect_features(f"{title} {desc}"),
            published=datetime.fromtimestamp(created / 1000).isoformat(timespec="seconds") if created else "",
        ))
    return out


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"][NAME]
    out: list[Listing] = []
    q = params(cfg["recherche"], cfg["ville"])
    for page in range(1, int(scfg.get("max_pages", 5)) + 1):
        print(f"    page {page}…")
        session._pause()
        r = session.s.get(API, params=q, headers=_HEADERS, timeout=session.timeout)
        if r.status_code in (401, 403, 429):
            raise SourceBlocked(f"le site a refusé la requête (HTTP {r.status_code})")
        r.raise_for_status()
        d = r.json()
        items = (((d.get("data") or {}).get("section") or {}).get("payload") or {}).get("items") or []
        out += parse_items(items, cfg["ville"])
        nxt = (d.get("meta") or {}).get("next_page")
        if not items or not nxt:
            break
        q = {"next_page": nxt}
    return out
