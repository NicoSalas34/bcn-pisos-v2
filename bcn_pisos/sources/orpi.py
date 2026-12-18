"""Orpi (France): the city's rental page (/location-immobiliere-<ville>/louer-appartement/, 15
listings a page). Each result card carries the site's own tracking data (JSON: price, pièces,
surface, quartier, floor, position, agency); the listing's own page carries the full listing
(data-estate JSON: description, charges, deposit, fees), read for new listings only.

The site's search with filters (/recherche/...) is closed to programs by its robots.txt, so
this reads the unfiltered city page: the criteria then filter price and size."""
from __future__ import annotations

import html as htmlmod
import json
import re

import requests
from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, normalize, parse_price, parse_size, to_float
from ..villes import district_for

NAME = "orpi"
LABEL = "Orpi"
PAYS = "fr"
BASE = "https://www.orpi.com"
PER_PAGE = 15


def city_slug(ville: dict) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")


def search_url(ville: dict, page: int, chemin: str | None = None) -> str:
    """e.g. /location-immobiliere-montpellier/louer-appartement/ then ?page=2 (config `chemin`:
    the part after /location-immobiliere-, e.g. "montpellier/louer-appartement")."""
    chemin = (chemin or f"{city_slug(ville)}/louer-appartement").strip("/")
    url = f"{BASE}/location-immobiliere-{chemin}/"
    return url if page == 1 else f"{url}?page={page}"


def _json_attr(node, attr: str) -> dict:
    raw = node.get(attr) if node is not None else None
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _letter(v) -> str:
    """The site's energy class: 1..7 for A..G (sometimes already a letter)."""
    if isinstance(v, str) and re.fullmatch(r"[A-Ga-g]", v.strip()):
        return v.strip().upper()
    f = to_float(v)
    return "ABCDEFG"[int(f) - 1] if f is not None and 1 <= f <= 7 else ""


def _rooms(pieces) -> int | None:
    p = to_float(pieces)
    return max(0, int(p) - 1) if p is not None else None


def _title(pieces, size, quartier: str, meuble: bool) -> str:
    p = to_float(pieces)
    t = "studio" if p == 1 else f"T{int(p)}" if p else ""
    return " ".join(x for x in ["Appartement", t, "meublé" if meuble else "",
                                f"{size:g} m²" if size else "", f"— {quartier}" if quartier else ""] if x)


def parse_page(html: str, ville: dict) -> list[Listing]:
    """The result cards of the city's own list (not the "communes à proximité" carousel)."""
    soup = BeautifulSoup(html, "lxml")
    box = soup.find(attrs={"data-oncrawl": "estate-list"})
    if box is None:
        return []
    out = []
    for art in box.find_all("article", attrs={"data-reference": True}):
        ref = art["data-reference"]
        link = art.select_one("a.c-overlay__link[href]") or art.find("a", href=re.compile(r"^/annonce-"))
        if not link:
            continue
        href = link["href"]
        url = href if href.startswith("http") else BASE + href
        data = _json_attr(art.find(attrs={"data-eulerian-action": True}), "data-eulerian-action")

        def text(key):
            el = art.find(attrs={"data-oncrawl": key})
            return clean(el.get_text(" ", strip=True)) if el else ""
        price = to_float(data.get("prdamount")) or parse_price(text("estate-price"))
        size = to_float(data.get("surfaceBien")) or parse_size(text("estate-surface").replace("m 2", "m²"))
        pieces = data.get("nbPieces")
        if pieces is None:
            m = re.search(r"(\d+)\s*pi[eè]ce", text("estate-rooms"))
            pieces = int(m.group(1)) if m else None
        location = text("estate-location")                   # "Montpellier - Boutonnet"
        quartier = clean(data.get("quartier") or (location.split(" - ", 1)[1] if " - " in location else ""))
        meuble = bool(data.get("meuble"))
        m = re.search(r"-(\d{5})-[0-9a-f]{8}-", href)
        cp = data.get("codePostal") or (m.group(1) if m else "")
        img = art.find("img")
        feats: list[str] = []
        for flag, name in (("meuble", "meublé"), ("ascenseur", "ascenseur"), ("nbTerrasses", "terrasse"),
                           ("piscine", "piscine"), ("nbGarage", "parking")):
            if data.get(flag) and name not in feats:
                feats.append(name)
        badges = [clean(b.get_text(" ", strip=True)) for b in art.select(".c-estate-thumb__badges .c-badge__text")]
        fiche = [x for x in [
            f"Étage : {data['etage']}" if data.get("etage") is not None else "",
            f"DPE : {_letter(data.get('dpe'))}" if _letter(data.get("dpe")) else "",
            f"GES : {_letter(data.get('ges'))}" if _letter(data.get("ges")) else "",
            *badges,
            f"Agence Orpi {data['agenceNom']}" if data.get("agenceNom") else "Agence Orpi",
        ] if x]
        out.append(Listing(
            source=NAME,
            source_id=ref,
            url=url,
            title=_title(pieces, size, quartier, meuble),
            price=price,
            size=size,
            rooms=_rooms(pieces),
            floor=str(data["etage"]) if data.get("etage") is not None else None,
            address=" ".join(x for x in [str(cp or ""), data.get("nomVille") or ""] if x),
            neighborhood=quartier,
            district=district_for(ville, quartier, location),
            lat=to_float(data.get("latitude")), lon=to_float(data.get("longitude")),
            image=(img.get("data-src") or img.get("src") or "") if img else "",
            features=feats,
            fiche=fiche,
        ))
    return out


def _eur(v) -> str:
    f = to_float(v)
    return f"{f:,.0f} €".replace(",", " ") if f is not None else ""


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and facts of one listing page (its data-estate JSON)."""
    soup = BeautifulSoup(html, "lxml")
    est = _json_attr(soup.find(attrs={"data-estate": True}), "data-estate")
    if not est:
        return "", []
    track = {}
    for node in soup.find_all(attrs={"data-eulerian-action": True}):
        d = _json_attr(node, "data-eulerian-action")
        if d.get("prdref") == est.get("reference"):
            track = d
            break
    desc = re.sub(r"<br\s*/?>", "\n", est.get("longAd") or "", flags=re.I)
    desc = htmlmod.unescape(re.sub(r"<[^>]+>", " ", desc)).strip()
    comfort = est.get("comfortFeatures") or []
    agency = est.get("agency") or {}
    fiche = [x for x in [
        f"Loyer hors charges : {_eur(est['priceHC'])}" if est.get("priceHC") else "",
        f"Charges : {_eur(est['chargeReserve'])} (provision)" if est.get("chargeReserve") else "",
        f"Dépôt de garantie : {_eur(est['deposit'])}" if est.get("deposit") else "",
        f"Honoraires : {_eur(est['agencyCommission'])}" if est.get("agencyCommission") else "",
        f"État des lieux : {_eur(est['inventoryOfFixtures'])}" if est.get("inventoryOfFixtures") else "",
        "Loyer encadré" + (f" (loyer de référence majoré : {_eur(est['increasedRefRent'])})"
                           if est.get("increasedRefRent") else "") if est.get("subjectToRentControl") else "",
        f"Complément de loyer : {_eur(est['rentAdd'])}" if est.get("rentAdd") else "",
        f"DPE : {_letter(track.get('dpe'))}" if _letter(track.get("dpe")) else "",
        f"GES : {_letter(track.get('ges'))}" if _letter(track.get("ges")) else "",
        f"Étage : {track['etage']}" if track.get("etage") is not None else "",
        "Ascenseur" if est.get("elevator") else "",
        "Meublé" if "furnished" in comfort else "",
        "Terrasse" if est.get("terrace") else "",
        "Balcon" if est.get("balcony") else "",
        "Parking" if est.get("garage") else "",
        f"Construit en {track['anneeConstruction']}" if track.get("anneeConstruction") else "",
        f"En ligne depuis le {str(est['onMarketSince'])[:10]}" if est.get("onMarketSince") else "",
        "Exclusivité" if est.get("isExclusive") else "",
        f"Agence Orpi {agency['name']}" + (f" ({agency['city']})" if agency.get("city") else "")
        if agency.get("name") else "",
    ] if x]
    return desc[:8000], fiche


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    out: list[Listing] = []
    seen: set[str] = set()
    for page in range(1, int(scfg.get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        html = session.get_html(search_url(ville, page, scfg.get("chemin")), label=f"{NAME}-{page}")
        items = [l for l in (parse_page(html, ville) if html else []) if l.source_id not in seen]
        if not items:
            break
        seen.update(l.source_id for l in items)
        out += items
        if len(items) < PER_PAGE or f"?page={page + 1}" not in html:
            break
    return out


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of new listings (the cards have no description)."""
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


def is_online(session, sid: str, url: str) -> bool | None:
    """The listing's own page: gone (404), sent elsewhere, or its data says let/disabled."""
    session._pause()
    try:
        r = session.s.get(url, timeout=session.timeout, allow_redirects=True)
    except requests.RequestException:
        return None
    if r.status_code in (404, 410):
        return False
    if r.status_code in (401, 403, 429):
        raise SourceBlocked(f"HTTP {r.status_code}")
    if not r.ok:
        return None
    if sid not in r.url:
        return False
    m = re.search(r'data-estate="([^"]+)"', r.text)
    if not m:
        return None
    try:
        est = json.loads(htmlmod.unescape(m.group(1)))
    except ValueError:
        return None
    return bool(est.get("enabled", True)) and not est.get("sold")
