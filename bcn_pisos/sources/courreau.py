"""Agence du Courreau (Montpellier): a local rental-management agency (gestion locative, centre
of Montpellier) with a few dozen flats to let. Its site (La Boîte Immo platform) has a page of
the city's flats to let (/location/1-montpellier/appartement/<page>), whose cards give the price
charges comprises, rooms and size; the own page of new listings gives the full description,
charges, deposit, agency fees, floor and furnished or not (JSON-LD and a table of facts).

Other agencies on the same platform (e.g. www.unik-immo.com) have the same pages: set
`site` and `chemin` to read one of them instead."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, normalize, parse_price, parse_size, to_float
from ..villes import district_for

NAME = "courreau"
PAYS = "fr"
SITE = "https://www.agenceducourreau.fr"
CHEMIN = "1-montpellier"          # the site's own id of Montpellier


def search_url(site: str, chemin: str, page: int, type_: str = "appartement") -> str:
    return f"{site.rstrip('/')}/location/{chemin.strip('/')}/{type_}/{page}"


def _pieces(text: str) -> int | None:
    t = normalize(text)
    if "studio" in t:
        return 1
    m = re.search(r"(\d+)\s*pieces?", t)
    return int(m.group(1)) if m else None


def is_colocation(title: str) -> bool:
    return "colocation" in normalize(title)


def parse_page(html: str, ville: dict, site: str = SITE, colocations: bool = False) -> list[Listing]:
    """The listings of one results page (rooms in a flat share left out unless `colocations`)."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for art in soup.select("article.property-listing-v1__item"):
        link = art.select_one("a.property-listing-v1__item-text[href]") or art.select_one("a[href*='/location/']")
        if not link:
            continue
        href = link["href"]
        m = re.search(r"/(\d+)-[^/]*/?$", href)
        if not m:
            continue
        name = clean(link.get_text(" ", strip=True))
        if not colocations and is_colocation(name):
            continue
        place = clean(" ".join(s.get_text(" ", strip=True) for s in art.select(".title__content span")))
        compo = clean((art.select_one(".property-listing-v1__item-compo") or link).get_text(" ", strip=True))
        price_el = art.select_one(".property-listing-v1__price-value")
        img = art.select_one("img[data-src]") or art.select_one("img[src^='http'], img[src^='//']")
        src = (img.get("data-src") or img.get("src") or "") if img else ""
        pieces = _pieces(compo)
        out.append(Listing(
            source=NAME, source_id=m.group(1),
            url=href if href.startswith("http") else site.rstrip("/") + href,
            title=" ".join(x for x in [name, f"— {place}" if place else ""] if x),
            price=parse_price(price_el.get_text(" ", strip=True)) if price_el else None,
            size=parse_size(compo),
            rooms=max(0, pieces - 1) if pieces else None,
            address=place,
            district=district_for(ville, name),
            image="https:" + src if src.startswith("//") else src,
            features=detect_features(name),
        ))
    return out


def _listing_ld(soup: BeautifulSoup) -> dict:
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            d = json.loads(sc.string or "")
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("@type") == "RealEstateListing":
            return d
    return {}


def _agency(soup: BeautifulSoup) -> str:
    """The agency's name, as its pages give it (JSON-LD RealEstateAgent)."""
    for sc in soup.find_all("script", type="application/ld+json"):
        m = re.search(r'"@type"\s*:\s*"RealEstateAgent"[^}]*?"name"\s*:\s*"([^"]+)"', sc.string or "", re.S)
        if m:
            return clean(m.group(1)).title()
    return ""


def _facts(soup: BeautifulSoup) -> dict[str, str]:
    """The table of facts: "Meublé" → "OUI", "Etage" → "1"..."""
    out = {}
    for row in soup.select(".table-aria__tr"):
        k, v = row.select_one(".table-aria__td--title"), row.select_one(".table-aria__td--value")
        if k and v:
            out[clean(k.get_text(" "))] = clean(v.get_text(" "))
    return out


def _amount(text: str, label: str) -> float | None:
    m = re.search(label + r"[^:\n]{0,40}:\s*(\d[\d\s.]*(?:,\d+)?)\s*€", text, re.I)
    return to_float(re.sub(r"[\s.]", "", m.group(1)).replace(",", ".")) if m else None


def _eur(f: float | None) -> str:
    return (f"{f:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " €") if f else ""


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and facts of one listing page."""
    soup = BeautifulSoup(html, "lxml")
    box = soup.select_one(".property-detail-v2__description__text")
    desc = box.get_text("\n", strip=True) if box else ""
    if not desc:
        desc = (_listing_ld(soup).get("description") or "").strip()
    facts = _facts(soup)
    d = _listing_ld(soup)
    table = next((v for k, v in facts.items() if k.startswith("Charges locatives")), "")
    m = re.search(r"\d[\d\s]*(?:,\d+)?", table)
    charges = to_float(re.sub(r"\s", "", m.group(0)).replace(",", ".")) if m else None
    if charges is None:
        charges = _amount(desc, r"(?:forfait de |provisions? (?:sur|pour) (?:les )?)charges")
    depot = _amount(desc, "Dépôt de garantie")
    fees = _amount(desc, "Honoraires")
    meuble = facts.get("Meublé", "").upper()
    etage = facts.get("Etage") or facts.get("Étage")
    fiche = [x for x in [
        f"Charges : {_eur(charges)}" if charges else "",
        f"Dépôt de garantie : {_eur(depot)}" if depot else "",
        f"Honoraires : {_eur(fees)}" if fees else "",
        f"Étage : {etage}" if etage else "",
        "Ascenseur" if facts.get("Ascenseur", "").upper() == "OUI" else "",
        "Meublé" if meuble == "OUI" else "Non meublé" if meuble == "NON" else "",
        f"Chauffage : {facts['Mode de chauffage']}" if facts.get("Mode de chauffage") else "",
        f"Publiée le {d['datePosted']}" if d.get("datePosted") else "",
        _agency(soup) if _agency(soup).lower().startswith("agence") else f"Agence {_agency(soup)}" if _agency(soup) else "",
    ] if x]
    return desc[:8000], fiche


def detail_listing(html: str, ville: dict) -> Listing | None:
    """A whole listing from its own page (used by tests)."""
    soup = BeautifulSoup(html, "lxml")
    d = _listing_ld(soup)
    if not d:
        return None
    offer = d.get("mainEntity") or {}
    item = offer.get("itemOffered") or {}
    addr = item.get("address") or {}
    desc, fiche = parse_detail(html)
    pieces = to_float(item.get("numberOfRooms"))
    mp = soup.select_one(".module-map-poi[data-lat]")
    imgs = item.get("image") or []
    img = imgs[0] if isinstance(imgs, list) and imgs else ""
    m = re.search(r"/(\d+)-[^/]*/?$", d.get("url") or "")
    return Listing(
        source=NAME, source_id=m.group(1) if m else "", url=d.get("url") or "",
        title=clean(d.get("name") or ""), price=to_float(offer.get("price")),
        size=to_float((item.get("floorSize") or {}).get("value")),
        rooms=max(0, int(pieces) - 1) if pieces else None,
        floor=next((x.split(": ", 1)[1] for x in fiche if x.startswith("Étage")), None),
        address=" ".join(x for x in [addr.get("postalCode") or "", addr.get("addressLocality") or ""] if x),
        district=district_for(ville, desc[:400]),
        lat=to_float(mp.get("data-lat")) if mp else None, lon=to_float(mp.get("data-lng")) if mp else None,
        geo_precision="quartier" if mp else "",
        image="https:" + img if img.startswith("//") else img,
        description=desc, features=detect_features(desc),
        published=str(d.get("datePosted") or "")[:19], fiche=fiche,
    )


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    site = scfg.get("site") or SITE
    chemin = scfg.get("chemin") or CHEMIN
    out: list[Listing] = []
    seen: set[str] = set()
    for type_ in scfg.get("types") or ["appartement"]:
        for page in range(1, int(scfg.get("max_pages", 3)) + 1):
            print(f"    {type_} page {page}…")
            html = session.get_html(search_url(site, chemin, page, type_), label=f"{NAME}-{page}")
            items = parse_page(html, ville, site, bool(scfg.get("colocations"))) if html else []
            new = [l for l in items if l.source_id not in seen]
            seen.update(l.source_id for l in new)
            out += new
            if not html or f"/{type_}/{page + 1}\"" not in html:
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
