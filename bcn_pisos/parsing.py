"""Text helpers shared by the sources: numbers, districts, features, HTML cards."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from .models import Listing

# --------------------------------------------------------------------- numbers

_NUM = r"(\d{1,3}(?:[.\s ]\d{3})+|\d+)(?:,\d+)?"


def _to_number(raw: str) -> float:
    raw = raw.replace(" ", "").replace(" ", "")
    if "," in raw and re.search(r",\d{1,2}$", raw):     # 1.250,50
        raw = raw.replace(".", "").replace(",", ".")
    else:                                               # 1.250 / 1,250
        raw = raw.replace(".", "").replace(",", "")
    return float(raw)


def parse_price(text: str | None) -> float | None:
    if not text:
        return None
    m = re.search(_NUM + r"\s*(?:€|eur)", text, re.I) or re.search(r"€\s*" + _NUM, text)
    if not m:
        m = re.fullmatch(r"\s*" + _NUM + r"\s*", text)
    if not m:
        return None
    full = m.group(0)
    num = re.search(r"\d[\d.,\s ]*", full).group(0).strip()
    try:
        value = _to_number(num)
    except ValueError:
        return None
    return value if 100 <= value <= 50000 else None


def parse_size(text: str | None) -> float | None:
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*m(?:²|2|\b)", text)
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    return value if 10 <= value <= 2000 else None


def parse_rooms(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"(\d+)\s*(?:habs?\.?\b|habitaci|dormitori|chambres?|bedrooms?)", text, re.I)
    if m:
        return int(m.group(1))
    if re.search(r"\bestudio\b|\bstudio\b|\bloft\b", text, re.I):
        return 0
    return None


def parse_bathrooms(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"(\d+)\s*(?:baños?|banys?|bathrooms?|wc)\b", text, re.I)
    return int(m.group(1)) if m else None


def parse_floor(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r"(\d+)\s*[ªº°]?\s*planta|planta\s*(\d+)", text, re.I)
    if m:
        return m.group(1) or m.group(2)
    for word, label in (("ático", "ático"), ("atico", "ático"), ("bajo", "bajo"),
                        ("entresuelo", "entresuelo"), ("principal", "principal")):
        if re.search(rf"\b{word}\b", text, re.I):
            return label
    return None


FEATURES = {
    "ascenseur": [r"ascensor", r"\bconserje", r"elevator", r"ascenseur"],
    "terrasse": [r"terraza", r"terrassa", r"terrasse"],
    "balcon": [r"balc[oó]n", r"balcó"],
    "meublé": [r"(?<!sin )(?<!no )amueblad", r"(?<!no )moblat", r"(?<!un)furnished", r"(?<!non )(?<!non-)\bmeubl(?:é|ée|és|ées)(?![\wéè])"],
    "climatisation": [r"aire acondicionado", r"climatizaci", r"\baa\b", r"climatis", r"\bclim\b",
                      r"pompe [àa] chaleur r[ée]versible"],
    "chauffage": [r"calefacci", r"chauffage"],
    "parking": [r"parking", r"garaje", r"plaza de aparcamiento", r"\bgarage\b", r"stationnement",
                r"place de parc"],
    "piscine": [r"piscina", r"piscine"],
    "extérieur": [r"\bexterior\b", r"\bjardin\b", r"\bloggia\b"],
    "animaux acceptés": [r"mascotas", r"admite animales", r"animaux (accept|autoris|bienvenus)"],
}


_UNFURNISHED = re.compile(
    r"non[ -]?meubl|\b(?:location|logement|appartement|studio|bail|lou[ée])\s+(?:en\s+)?vide\b|"
    r"\bsin amueblar|\bsin muebles|\bno amueblad|\b(?:piso|vivienda)\s+vac[ií][oa]\b|\bsense mobles|\bno moblat|"
    r"\bunfurnished|\bnot furnished", re.I)
# "meublé" needs its accent: "meuble" / "meubles" is a piece of furniture ("meuble vasque",
# "meubles hauts"); without accents only in capitals ("APPARTEMENT MEUBLE").
_FURNISHED = re.compile(
    r"(?<!non )(?<!non-)\bmeubl(?:é|ée|és|ées)(?![\wéè])|(?<!sin )(?<!no )(?:\b|semi-?)amueblad[oa]s?\b|(?<!no )\bmoblat|"
    r"(?<!un)\bfurnished\b", re.I)
_FURNISHED_CAPS = re.compile(r"(?<!NON )(?<!NON-)\bMEUBLEE?S?\b")
# furniture the text lists when it does not say "furnished": a sofa, a bed, bedding, dishes
_FURNITURE = re.compile(
    r"\bcanap[ée]s?\b|\bclic-?clac|\bliterie|\blinge de maison|(?<!lave-)(?<!lave )\bvaisselle|\bmatelas|\btable et chaises|"
    r"\bsof[aá]s?\b|\bsof[aá][ -]cama|\bcama (?:doble|de matrimonio|individual|de \d)|\bcolch[oó]n|\bmenaje|"
    r"\bropa de cama|\bmesa y sillas|\bllit doble|\bsofà|\bdouble bed|\bsofa bed|\bbed linen", re.I)


def _says(text: str) -> str:
    """"meublé", "non meublé", "" (not said) or "both" ("con o sin muebles")."""
    no = bool(_UNFURNISHED.search(text))
    yes = bool(_FURNISHED.search(text) or _FURNISHED_CAPS.search(text))
    return "both" if no and yes else "non meublé" if no else "meublé" if yes else ""


def furnished_status(title: str, description: str, fiche: list[str] | None = None) -> str:
    """"meublé", "non meublé" or "" (not said, or said both ways).

    What the title and description say first: the site's box ("Non meublé") is often left
    at its default by the agency, while its own text says "appartement T2 meublé". The box
    decides when the text is silent or says both; then furniture the text lists (a sofa,
    a double bed, bedding) means furnished."""
    text = f"{title or ''}\n{description or ''}"
    said = _says(text)
    if said in ("meublé", "non meublé"):
        return said
    box = _says(" | ".join(fiche or []))
    if box in ("meublé", "non meublé"):
        return box
    if not said and box != "both" and _FURNITURE.search(text):
        return "meublé"
    return ""


def detect_features(text: str) -> list[str]:
    low = text.lower()
    found = [name for name, patterns in FEATURES.items() if any(re.search(p, low) for p in patterns)]
    if "meublé" in FEATURES and "meublé" not in found and _FURNISHED_CAPS.search(text):
        found.append("meublé")             # "APPARTEMENT MEUBLE": capitals without accents
    return found


# ------------------------------------------------------------------- districts

DISTRICTS = [
    "Ciutat Vella", "Eixample", "Sants-Montjuïc", "Les Corts", "Sarrià-Sant Gervasi",
    "Gràcia", "Horta-Guinardó", "Nou Barris", "Sant Andreu", "Sant Martí",
]

# Keywords (accent-free, lowercase) of the 73 barris, mapped to their district.
# Order matters: more specific keywords first.
_BARRIS = [
    ("Sarrià-Sant Gervasi", ["sant gervasi", "sarria", "tres torres", "bonanova", "galvany",
                             "putxet", "farro", "vallvidrera", "tibidabo", "les planes"]),
    ("Sant Martí", ["poblenou", "poble nou", "vila olimpica", "diagonal mar", "front maritim",
                    "besos", "maresme", "provencals", "sant marti", "verneda", "la pau",
                    "camp de l'arpa", "camp de l arpa", "el clot", "clot", "llacuna"]),
    ("Sants-Montjuïc", ["poble sec", "poble-sec", "poblesec", "marina del prat", "marina de port",
                        "font de la guatlla", "hostafrancs", "bordeta", "sants", "montjuic",
                        "zona franca"]),
    ("Ciutat Vella", ["ciutat vella", "raval", "gotic", "gothic", "barceloneta", "sant pere",
                      "santa caterina", "la ribera", "born"]),
    ("Eixample", ["eixample", "ensanche", "fort pienc", "sagrada familia", "sant antoni",
                  "dreta de l", "esquerra de l", "derecha del", "izquierda del"]),
    ("Les Corts", ["les corts", "maternitat", "sant ramon", "pedralbes"]),
    ("Gràcia", ["gracia", "vallcarca", "penitents", "el coll", "la salut", "camp d'en grassot",
                "camp d en grassot"]),
    ("Horta-Guinardó", ["guinardo", "horta", "can baro", "font d'en fargues", "font d en fargues",
                        "carmel", "teixonera", "sant genis", "montbau", "vall d'hebron",
                        "vall d hebron", "la clota"]),
    ("Nou Barris", ["nou barris", "vilapicina", "torre llobeta", "porta", "turo de la peira",
                    "can peguera", "guineueta", "canyelles", "roquetes", "verdun", "prosperitat",
                    "trinitat nova", "torre baro", "ciutat meridiana", "vallbona"]),
    ("Sant Andreu", ["sant andreu", "trinitat vella", "baro de viver", "bon pastor", "sagrera",
                     "congres", "indians", "navas"]),
]


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", strip_accents(text or "").lower().replace("’", "'")).strip()


def guess_district(*texts: str | None) -> str:
    blob = " " + normalize(" ".join(t for t in texts if t)) + " "
    if not blob.strip():
        return ""
    for district, keywords in _BARRIS:
        for kw in keywords:
            if re.search(rf"(?<![a-z]){re.escape(kw)}(?![a-z])", blob):
                return district
    return ""


def canonical_district(name: str) -> str:
    """Map a free-form district name to one of DISTRICTS (or '')."""
    n = normalize(name)
    for d in DISTRICTS:
        if normalize(d) == n:
            return d
    return guess_district(name)


# ------------------------------------------------------------------ misc utils

def id_from_url(url: str) -> str:
    nums = re.findall(r"\d{5,}", url)
    if nums:
        return nums[-1]
    return hashlib.sha1(url.encode()).hexdigest()[:12]


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def to_float(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------- HTML card parser

_LINK_ATTRS = ("data-href", "data-lnk-href", "data-url", "data-link")
_ID_ATTRS = ("data-id", "data-adid", "data-ad-id", "data-property-id", "id")
_LAT_ATTRS = ("data-lat", "data-latitude")
_LON_ATTRS = ("data-lng", "data-lon", "data-longitude")


def _first_attr(node: Tag, attrs) -> str | None:
    for a in attrs:
        if node.get(a):
            return node[a]
    for a in attrs:
        sub = node.find(attrs={a: True})
        if sub is not None:
            return sub[a]
    return None


def _image(node: Tag) -> str:
    for img in node.find_all(["img", "source"]):
        for a in ("data-src", "data-original", "data-lazy", "src", "srcset", "data-srcset"):
            val = img.get(a)
            if val and not val.startswith("data:") and not val.endswith(".svg"):
                return val.split(",")[0].split(" ")[0]
    return ""


def _text_of(node: Tag, selectors: list[str]) -> str:
    for sel in selectors:
        el = node.select_one(sel)
        if el is not None:
            txt = clean(el.get("title") or el.get_text(" "))
            if txt:
                return txt
    return ""


def parse_cards(html: str, base_url: str, source: str, card_selectors: list[str],
                link_filter: str | None = None) -> list[Listing]:
    """Generic listing-card parser.

    It tries each CSS selector until one matches, then reads every card with
    tolerant heuristics (regex on the card text, common data-* attributes), so
    it keeps working when a site renames a CSS class.
    """
    soup = BeautifulSoup(html, "lxml")
    cards: list[Tag] = []
    for sel in card_selectors:
        cards = soup.select(sel)
        if cards:
            break

    listings: list[Listing] = []
    seen: set[str] = set()
    for card in cards:
        url = _first_attr(card, _LINK_ATTRS)
        if not url:
            for a in card.find_all("a", href=True):
                href = a["href"]
                if href.startswith(("#", "javascript", "mailto", "tel")):
                    continue
                if link_filter and not re.search(link_filter, href):
                    continue
                url = href
                break
        if not url:
            continue
        url = urljoin(base_url, url)
        if url in seen:
            continue
        seen.add(url)

        text = clean(card.get_text(" "))
        title = _text_of(card, ["h2", "h3", "[class*=title] a", "[class*=title]", "a[title]"])
        price_txt = _text_of(card, ["[itemprop=price]", "[class*=price]", "[class*=Price]"])
        location = _text_of(card, ["[class*=location]", "[class*=address]", "[class*=subtitle]",
                                   "[class*=ubicacion]", "[class*=zone]"])
        sid = card.get("data-id") or card.get("data-adid") or id_from_url(url)
        lat = to_float(_first_attr(card, _LAT_ATTRS))
        lon = to_float(_first_attr(card, _LON_ATTRS))
        desc = _text_of(card, ["[class*=description]", "[class*=desc]", "p.ad-preview__description"])

        listings.append(Listing(
            source=source,
            source_id=str(sid),
            url=url,
            title=title,
            price=parse_price(price_txt) or parse_price(text),
            size=parse_size(text),
            rooms=parse_rooms(text),
            bathrooms=parse_bathrooms(text),
            floor=parse_floor(text),
            address=location,
            district=guess_district(location, title),
            lat=lat,
            lon=lon,
            image=urljoin(base_url, _image(card)) if _image(card) else "",
            description=desc,
            features=detect_features(text),
        ))
    return listings


# ------------------------------------------------------------------- JSON-LD

_LD_TYPES = {"apartment", "singlefamilyresidence", "residence", "house", "accommodation",
             "product", "offer", "realestatelisting"}


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def parse_jsonld(html: str, base_url: str, source: str) -> list[Listing]:
    """Fallback: schema.org data embedded in the page."""
    soup = BeautifulSoup(html, "lxml")
    out: list[Listing] = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for node in _walk(data):
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if not any(str(t).lower() in _LD_TYPES for t in types if t):
                continue
            offers = node.get("offers") if isinstance(node.get("offers"), dict) else {}
            url = node.get("url") or offers.get("url")
            if not url:
                continue
            url = urljoin(base_url, url)
            geo = node.get("geo") or {}
            addr = node.get("address") or {}
            addr_txt = clean(" ".join(str(v) for k, v in addr.items() if not k.startswith("@"))) if isinstance(addr, dict) else clean(str(addr))
            size = node.get("floorSize")
            size = to_float(size.get("value")) if isinstance(size, dict) else to_float(size)
            image = node.get("image")
            if isinstance(image, list):
                image = image[0] if image else ""
            if isinstance(image, dict):
                image = image.get("url", "")
            name = clean(node.get("name"))
            desc = clean(node.get("description"))
            out.append(Listing(
                source=source, source_id=id_from_url(url), url=url, title=name,
                price=to_float(offers.get("price") or node.get("price")),
                size=size, rooms=int(to_float(node.get("numberOfRooms")) or 0) or parse_rooms(name),
                address=addr_txt, district=guess_district(addr_txt, name),
                lat=to_float(geo.get("latitude")), lon=to_float(geo.get("longitude")),
                image=image or "", description=desc, features=detect_features(f"{name} {desc}"),
            ))
    # de-duplicate by URL
    uniq = {l.url: l for l in out}
    return list(uniq.values())
