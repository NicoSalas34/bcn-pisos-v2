"""Distances and travel-time estimates to the place of work (config section `trajet`),
and geocoding of listings that come without coordinates, within the search's city (`ville`).

The travel time is an estimate from the straight-line distance, not a route: in Barcelona,
door to door by metro/bus is about 8 min (walking, waiting) plus ~4.8 min per km as the crow
flies (a rough calibration on usual metro trips across the city).
"""
from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path

import requests

from .models import Listing
from .parsing import clean

FIXED_MIN = 8.0          # walking to/from stations, waiting
MIN_PER_KM = 4.76        # 1.35 detour factor at ~17 km/h average transit speed

# Rough centre of each district: last resort when nothing more precise is known.
CENTROIDS = {
    "Ciutat Vella": (41.3815, 2.1765), "Eixample": (41.3925, 2.1630),
    "Sants-Montjuïc": (41.3735, 2.1420), "Les Corts": (41.3855, 2.1305),
    "Sarrià-Sant Gervasi": (41.4030, 2.1310), "Gràcia": (41.4045, 2.1555),
    "Horta-Guinardó": (41.4200, 2.1630), "Nou Barris": (41.4395, 2.1770),
    "Sant Andreu": (41.4340, 2.1900), "Sant Martí": (41.4080, 2.2000),
}
BCN_CENTRE = (41.3874, 2.1686)


def km_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def estimate_minutes(km: float, dest: dict | None = None) -> int:
    """Door to door by public transport. `trajet.minutes_fixes` / `minutes_par_km` adjust it to a
    city (defaults calibrated on Barcelona's metro)."""
    fixed = float((dest or {}).get("minutes_fixes") or FIXED_MIN)
    per_km = float((dest or {}).get("minutes_par_km") or MIN_PER_KM)
    return round(fixed + per_km * km)


def position(d: dict, ville: dict | None = None) -> tuple[float | None, float | None, str]:
    """A listing's position, or its neighbourhood's centre: (lat, lon, precision)."""
    lat, lon, precision = d.get("lat"), d.get("lon"), d.get("geo_precision") or "annonce"
    if lat is not None and lon is not None:
        return lat, lon, precision
    quartiers = (ville or {}).get("quartiers") or CENTROIDS
    c = quartiers.get(d.get("district") or "")
    if c:
        return c[0], c[1], "district"
    return None, None, ""


def travel(d: dict, dest: dict, ville: dict | None = None) -> dict:
    """Travel fields for one listing (as a dict): minutes, km and how precise the position is."""
    lat, lon, precision = position(d, ville)
    if lat is None:
        return {"trajet_min": None, "trajet_km": None, "trajet_precision": ""}
    km = km_between(lat, lon, dest["lat"], dest["lon"])
    return {"trajet_min": estimate_minutes(km, dest), "trajet_km": round(km, 1), "trajet_precision": precision}


# ---------------------------------------------------------------- geocoding

NOMINATIM = "https://nominatim.openstreetmap.org/search"
# Nominatim's usage policy asks for an identifying User-Agent, at most one request per
# second, and caching of results.
UA = "bcn-pisos/1.0 (recherche personnelle de logement)"
_STREET = re.compile(r"\b(?:en|in)\s+((?:carrer|calle|c/|avinguda|avenida|av\.|passeig|paseo|plaça|plaza|"
                     r"passatge|pasaje|ronda|rambla|via|travessera|travesía|gran via)\b[^,(]*)", re.I)


# OpenStreetMap names Barcelona's streets in Catalan; listings often use Spanish.
_CATALAN = [(r"^calle\b|^c/", "Carrer"), (r"^avenida\b|^av\.", "Avinguda"), (r"^paseo\b", "Passeig"),
            (r"^plaza\b", "Plaça"), (r"^pasaje\b", "Passatge"), (r"^travesía\b", "Travessera")]


def _to_catalan(street: str) -> str:
    for pat, cat in _CATALAN:
        street = re.sub(pat, cat, street, flags=re.I)
    return street


# French street names, found anywhere in the title or description ("216 avenue de Lodève")
_FR_STREET = re.compile(
    r"\b(?:(\d{1,4})(?:\s*(?:bis|ter))?\s*,?\s+)?((?i:rue|avenue|av\.|boulevard|bd|place|allée|allee|impasse|"
    r"chemin|cours|quai|esplanade|route|square|passage|rond-point)\s+(?:de la |de l'|des |du |de |d')?"
    r"[A-ZÉÈÀÂÎÔÛÇ][\wÀ-ÿ'’-]+(?:[ \t]+(?:[A-ZÉÈÀÂÎÔÛÇ][\wÀ-ÿ'’-]+|de|du|des|la|le|d'))*)", re.U)


def _queries_fr(l: Listing, city: str) -> list[tuple[str, str]]:
    out = []
    for text in (l.title or "", l.description or ""):
        for m in _FR_STREET.finditer(text):
            street = re.sub(r"\s+(de|du|des|la|le|d')$", "", clean(m.group(2)))
            if m.group(1):
                out.append((f"{m.group(1)} {street}, {city}", "rue"))
            out.append((f"{street}, {city}", "rue"))
        if out:
            break
    if l.neighborhood:
        out.append((f"{clean(l.neighborhood)}, {city}", "quartier"))
    return out[:4]


def _queries(l: Listing, ville: dict | None = None) -> list[tuple[str, str]]:
    """What to look up, most precise first: (query, precision)."""
    city = (ville or {}).get("geocodage") or "Barcelona"
    if (ville or {}).get("pays") == "fr":
        return _queries_fr(l, city)
    out = []
    title = l.title or ""
    m = _STREET.search(title)
    if m:
        street = _to_catalan(clean(m.group(1)))
        num = re.match(r"\s*,\s*(\d{1,4})\b", title[m.end():])
        if num:
            out.append((f"{street} {num.group(1)}, {city}", "rue"))
        out.append((f"{street}, {city}", "rue"))
    # "Piso en Calle X, 3, El Raval, Barcelona": the part before "Barcelona" is the neighbourhood
    parts = [clean(p) for p in title.split(",")]
    if len(parts) >= 3 and re.fullmatch(r"barcelona", parts[-1], re.I) and not parts[-2].isdigit():
        out.append((f"{parts[-2]}, {city}", "quartier"))
    for raw in (l.neighborhood, l.address):
        barri = clean((raw or "").split("(")[0].split(",")[0])
        if barri and not re.search(r"barcelona|^\d{5}", barri, re.I):
            out.append((f"{barri}, {city}", "quartier"))
            break
    return out


class Geocoder:
    def __init__(self, cache_path: Path, timeout: float = 15, ville: dict | None = None):
        ville = ville or {}
        self.centre = tuple(ville.get("centre") or BCN_CENTRE)
        self.radius = float(ville.get("rayon_km") or 12)
        self.country = (ville.get("pays") or "es").lower()
        self.path = Path(cache_path)
        self.cache: dict = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.timeout = timeout
        self._last = 0.0
        self.online = True

    def lookup(self, query: str):
        if query in self.cache:
            return self.cache[query]
        if not self.online:
            return None
        wait = 1.1 - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        try:
            lat0, lon0 = self.centre
            dlat = self.radius / 111.0
            dlon = self.radius / (111.0 * math.cos(math.radians(lat0)))
            r = requests.get(NOMINATIM, timeout=self.timeout, headers={"User-Agent": UA}, params={
                "q": query, "format": "jsonv2", "limit": 1, "countrycodes": self.country,
                "viewbox": f"{lon0 - dlon},{lat0 + dlat},{lon0 + dlon},{lat0 - dlat}", "bounded": 1})
            r.raise_for_status()
            res = r.json()
        except (requests.RequestException, ValueError):
            self.online = False      # no network or refused: keep going without positions
            return None
        hit = None
        if res:
            lat, lon = float(res[0]["lat"]), float(res[0]["lon"])
            if km_between(lat, lon, *self.centre) < self.radius:
                hit = [lat, lon]
        self.cache[query] = hit
        return hit

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=0), encoding="utf-8")


def fill_missing_positions(listings: list[Listing], cache_path: Path, ville: dict | None = None) -> int:
    """Gives a position to listings without coordinates (street, else neighbourhood)."""
    todo = [l for l in listings if l.lat is None or l.lon is None]
    if not todo:
        return 0
    geo, found = Geocoder(cache_path, ville=ville), 0
    for l in todo:
        for query, precision in _queries(l, ville):
            hit = geo.lookup(query)
            if hit:
                l.lat, l.lon, l.geo_precision = hit[0], hit[1], precision
                found += 1
                break
    geo.save()
    return found
