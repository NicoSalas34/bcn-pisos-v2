"""Citya (France): the city's rental pages (/annonces/location/appartement/<ville>-<insee>), whose
cards give price (charges comprises), rooms, size and postcode; then the own page of new listings,
whose JSON-LD holds the full description, charges, deposit, agency fees, energy rating, floor.
The site's robots.txt forbids its sort and price/rooms filters: the city pages are read as they
come (a few dozen listings in Montpellier) and the criteria are applied by the program."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, normalize, parse_price, parse_size, to_float
from ..villes import district_for

NAME = "citya"
PAYS = "fr"
BASE = "https://www.citya.com"


def city_slug(ville: dict) -> str:
    """Citya names a city "<name>-<code INSEE>", e.g. montpellier-34172."""
    name = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
    return f"{name}-{ville['code_insee']}" if ville.get("code_insee") else name


def search_url(ville: dict, page: int, type_: str = "appartement", chemin: str | None = None) -> str:
    url = f"{BASE}/annonces/location/{type_}/{chemin or city_slug(ville)}"
    return url if page == 1 else f"{url}?page={page}"


def _pieces(text: str) -> int | None:
    t = normalize(text)
    if "studio" in t:
        return 1
    m = re.search(r"(\d+)\s*pieces?", t) or re.search(r"\b[tf](\d)\b", t)
    return int(m.group(1)) if m else None


def parse_page(html: str, ville: dict) -> list[Listing]:
    """The listings of one results page."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for card in soup.select(".property-card[data-itemid]"):
        sid = card["data-itemid"]
        link = card.select_one("a[href*='/annonces/location/']")
        if not link:
            continue
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        name = clean(card.get("data-itemname") or link.get("title") or "")
        pieces = _pieces(name)
        place = ""
        for p in link.find_all("p"):
            txt = clean(p.get_text(" ", strip=True))
            if re.search(r"\(\d{5}\)", txt):
                place = txt
                break
        img = card.select_one("img[src*='/media/'], img[data-src*='/media/']")
        src = (img.get("src") or img.get("data-src") or "") if img else ""
        extras = [clean(s.get_text()) for s in card.select("span") if clean(s.get_text())]
        title = " ".join(x for x in [name, f"— {place}" if place else ""] if x)
        out.append(Listing(
            source=NAME, source_id=sid, url=url, title=title,
            price=to_float(card.get("data-price")) or parse_price(card.get_text(" ")),
            size=parse_size(name),
            rooms=max(0, pieces - 1) if pieces else None,
            address=place,
            district=district_for(ville, title),
            image=BASE + src if src.startswith("/") else src,
            features=detect_features(" ".join([name] + extras)),
        ))
    return out


def _eur(v) -> str:
    f = to_float(v)
    return (f"{f:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " €") if f is not None else ""


def _jsonld(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            d = json.loads(sc.string or "")
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("@type") == "RealEstateListing":
            return d
    return {}


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and facts of one listing page (its JSON-LD, plus the charges line)."""
    d = _jsonld(html)
    offer = d.get("mainEntity") or {}
    item = offer.get("itemOffered") or {}
    desc = (item.get("description") or "").strip()
    props = {p.get("name"): p.get("value") for p in item.get("additionalProperty") or [] if isinstance(p, dict)}
    amen = {p.get("name"): p.get("value") for p in item.get("amenityFeature") or [] if isinstance(p, dict)}
    specs = {normalize(s.get("description") or ""): s.get("price")
             for s in offer.get("priceSpecification") or [] if isinstance(s, dict)}
    m = re.search(r"Provisions? pour charges de (\d[\d\s.]*(?:,\d+)?)\s*€", html)
    charges = to_float(re.sub(r"[\s.]", "", m.group(1)).replace(",", ".")) if m else None
    agency = (offer.get("offeredBy") or {}).get("name") or ""
    fiche = [x for x in [
        f"Charges : {_eur(charges)} (provision)" if charges else "",
        f"Dépôt de garantie : {_eur(specs['depot de garantie'])}" if specs.get("depot de garantie") else "",
        f"Honoraires : {_eur(specs['honoraires a la charge du locataire'])}"
        if specs.get("honoraires a la charge du locataire") else "",
        f"DPE : {props['energyClass']}" if props.get("energyClass") else "",
        f"GES : {props['gesClass']}" if props.get("gesClass") else "",
        f"Étage : {item['floorLevel']}" if item.get("floorLevel") not in (None, "") else "",
        "Ascenseur" if amen.get("elevator") else "",
        "Meublé" if props.get("furnished") is True else "Non meublé" if props.get("furnished") is False else "",
        f"Chauffage : {props['heating']}" if props.get("heating") else "",
        f"Publiée le {str(d['datePosted'])[:10]}" if d.get("datePosted") else "",
        f"Disponible le {offer['availabilityStarts']}" if offer.get("availabilityStarts") else "",
        "Zone soumise à encadrement des loyers" if "encadrement des loyers" in desc else "",
        f"Agence {agency}" if agency else "Agence Citya",
    ] if x]
    return desc[:8000], fiche


def detail_listing(html: str, url: str, ville: dict) -> Listing | None:
    """A whole listing from its own page (used by tests and for a listing seen only there)."""
    d = _jsonld(html)
    if not d:
        return None
    offer = d.get("mainEntity") or {}
    item = offer.get("itemOffered") or {}
    desc, fiche = parse_detail(html)
    geo = item.get("geo") or {}
    addr = item.get("address") or {}
    rooms = item.get("numberOfRooms")
    return Listing(
        source=NAME, source_id=url.rstrip("/").rsplit("/", 1)[-1], url=d.get("url") or url,
        title=clean(d.get("name") or ""), price=to_float(offer.get("price")),
        size=to_float((item.get("floorSize") or {}).get("value")),
        rooms=max(0, int(rooms) - 1) if to_float(rooms) is not None else None,
        floor=str(item["floorLevel"]) if item.get("floorLevel") not in (None, "") else None,
        address=" ".join(x for x in [addr.get("postalCode") or "", addr.get("addressLocality") or ""] if x),
        district=district_for(ville, desc[:400]),
        lat=to_float(geo.get("latitude")), lon=to_float(geo.get("longitude")),
        image=d.get("image") or "", description=desc, features=detect_features(desc),
        published=str(d.get("datePosted") or "")[:19], fiche=fiche,
    )


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    out: list[Listing] = []
    seen: set[str] = set()
    for type_ in scfg.get("types") or ["appartement"]:
        for page in range(1, int(scfg.get("max_pages", 3)) + 1):
            print(f"    {type_} page {page}…")
            html = session.get_html(search_url(ville, page, type_, scfg.get("chemin")), label=f"{NAME}-{page}")
            items = [l for l in parse_page(html, ville) if l.source_id not in seen] if html else []
            if not items:
                break
            seen.update(l.source_id for l in items)
            out += items
            if f"?page={page + 1}" not in html:
                break
    return out


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of listings seen only on results pages (no description there)."""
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


def is_online(session, sid: str, url: str) -> bool | None:
    """The listing's page: gone (404, sent back to the search) or its offer no longer in stock."""
    session._pause()
    r = session.s.get(url, timeout=session.timeout)
    if r.status_code in (404, 410):
        return False
    if r.status_code in (401, 403, 429):
        raise SourceBlocked(f"HTTP {r.status_code}")
    if not r.ok:
        return None
    if sid not in r.url:
        return False
    d = _jsonld(r.text)
    if not d:
        return None
    return "InStock" in str((d.get("mainEntity") or {}).get("availability") or "InStock")
