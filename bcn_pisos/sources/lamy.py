"""Nexity's former agencies, now Lamy Immobilier (France). Nexity sold its rental and property
management business in 2024 (now the Evoriel group): nexity.fr only shows new builds, and the
old Nexity agencies' rentals are on lamy-immobilier.fr.

Reads the département's rental page to find the city's postcode pages (Montpellier: 34000,
34070, 34090...), then those pages, whose cards give price (charges comprises), rooms, size and
position; then the own page of new listings, whose JSON-LD holds the full description, charges,
deposit, agency fees and energy rating."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, normalize, parse_price, parse_size, to_float
from ..villes import district_for

NAME = "lamy"
PAYS = "fr"
BASE = "https://www.lamy-immobilier.fr"
ROOT = BASE + "/louer/louer-un-bien/annonces-de-biens-a-louer"

# département code → "<région>/<département>" as in the site's URLs
_DEPARTEMENTS = {"34": "occitanie/herault-34", "30": "occitanie/gard-30", "31": "occitanie/haute-garonne-31",
                 "11": "occitanie/aude-11", "66": "occitanie/pyrenees-orientales-66",
                 "13": "provence-alpes-cote-d-azur/bouches-du-rhone-13", "33": "nouvelle-aquitaine/gironde-33",
                 "69": "auvergne-rhone-alpes/rhone-69", "75": "ile-de-france/paris-75",
                 "44": "pays-de-la-loire/loire-atlantique-44", "59": "hauts-de-france/nord-59",
                 "35": "bretagne/ille-et-vilaine-35", "38": "auvergne-rhone-alpes/isere-38"}

_TYPES = {"appartement": "appartement", "maison": "maison"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize(text)).strip("-")


def city_pages(html: str, ville: dict) -> list[str]:
    """The city's postcode pages linked from the département page (montpellier-34000...)."""
    name = _slug(ville.get("geocodage") or ville["nom"])
    found = re.findall(r'href="([^"]*/annonces-de-biens-a-louer/[^"/]+/[^"/]+/' + re.escape(name) + r'-\d{5})"', html)
    out = []
    for u in found:
        u = BASE + u if u.startswith("/") else u
        if u not in out:
            out.append(u)
    return out


def _pieces(text: str) -> int | None:
    t = normalize(text)
    if "studio" in t:
        return 1
    m = re.search(r"(\d+)\s*pieces?", t)
    return int(m.group(1)) if m else None


def parse_page(html: str, ville: dict, types: list[str] | None = None) -> list[Listing]:
    """The listings of one results page (parkings and other types left out)."""
    soup = BeautifulSoup(html, "lxml")
    want = [_TYPES.get(t, t) for t in (types or ["appartement"])]
    out = []
    for card in soup.select(".estate-item"):
        link = card.select_one("a.estate-item__link[href]") or card.select_one("a[href*='-fl']")
        if not link:
            continue
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        m = re.search(r"-(fl\d+)/?$", url, re.I)
        if not m:
            continue
        infos = clean((card.select_one(".estate-item__infos") or link).get_text(" ", strip=True))
        if not any(normalize(infos).startswith(w) for w in want):
            continue
        place = clean((card.select_one(".estate-item__location") or soup.new_tag("p")).get_text(" ", strip=True))
        price_el = card.select_one(".price-for-map-inner") or card.select_one(".estate-item__price")
        pieces = _pieces(infos)
        img = card.select_one("img[src]")
        title = " ".join(x for x in [infos.replace(" · ", " "), f"— {place}" if place else ""] if x)
        out.append(Listing(
            source=NAME, source_id=m.group(1).upper(), url=url, title=title,
            price=parse_price(price_el.get_text(" ", strip=True)) if price_el else None,
            size=parse_size(infos),
            rooms=max(0, pieces - 1) if pieces else None,
            address=place,
            district=district_for(ville, title),
            lat=to_float(card.get("data-latitude")), lon=to_float(card.get("data-longitude")),
            image=img["src"] if img else "",
        ))
    return out


def _eur(v) -> str:
    f = to_float(v)
    return (f"{f:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " €") if f is not None else ""


def _listing_ld(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            d = json.loads(sc.string or "")
        except ValueError:
            continue
        for node in (d.get("@graph") or [d]) if isinstance(d, dict) else d:
            if isinstance(node, dict) and node.get("@type") == "RealEstateListing":
                return node
    return {}


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and facts of one listing page."""
    d = _listing_ld(html)
    item = d.get("mainEntity") or {}
    offer = item.get("offers") or {}
    desc = (d.get("description") or "").strip()
    props = {p.get("name"): p.get("value") for p in item.get("additionalProperty") or [] if isinstance(p, dict)}
    amen = {p.get("name"): p.get("value") for p in item.get("amenityFeature") or [] if isinstance(p, dict)}
    specs = {normalize(s.get("name") or ""): s.get("price") for s in offer.get("priceSpecification") or []
             if isinstance(s, dict)}
    text = BeautifulSoup(html, "lxml").get_text("\n", strip=True)

    def after(label: str) -> str:
        m = re.search(r"(?:^|\n)" + re.escape(label) + r"\n([^\n]+)", text)
        return m.group(1).strip() if m else ""
    meuble = after("Meublé")
    dispo = re.search(r"Disponible le (\d{2}/\d{2}/\d{4})", text)
    fiche = [x for x in [
        f"Charges : {_eur(specs['charges mensuelles'])}" if specs.get("charges mensuelles") else "",
        f"Dépôt de garantie : {_eur(specs['depot de garantie'])}" if specs.get("depot de garantie") else "",
        f"Honoraires : {_eur(specs['honoraires ttc a la charge du locataire'])}"
        if specs.get("honoraires ttc a la charge du locataire") else "",
        f"DPE : {props['Classe énergie (DPE)']}" if props.get("Classe énergie (DPE)") else "",
        f"GES : {props['Classe climat (GES)']}" if props.get("Classe climat (GES)") else "",
        f"Étage : {item['floorLevel']}" if item.get("floorLevel") not in (None, "") else "",
        "Ascenseur" if amen.get("Ascenseur") else "",
        "Meublé" if meuble == "Oui" else "Non meublé" if meuble == "Non" else "",
        f"Publiée le {d['datePosted']}" if d.get("datePosted") else "",
        f"Disponible le {dispo.group(1)}" if dispo else "",
        "Zone soumise à encadrement des loyers" if after("Zone soumise à encadrement des loyers") == "OUI" else "",
        "Agence Lamy (ex-Nexity)",
    ] if x]
    return desc[:8000], fiche


def detail_listing(html: str, ville: dict) -> Listing | None:
    """A whole listing from its own page (used by tests)."""
    d = _listing_ld(html)
    if not d:
        return None
    item = d.get("mainEntity") or {}
    offer = item.get("offers") or {}
    addr = item.get("address") or {}
    desc, fiche = parse_detail(html)
    beds = item.get("numberOfBedrooms")
    rooms = item.get("numberOfRooms")
    imgs = d.get("image") or []
    return Listing(
        source=NAME, source_id=str(d.get("identifier") or ""), url=d.get("url") or "",
        title=clean((d.get("name") or "").replace("·", " ")), price=to_float(offer.get("price")),
        size=to_float((item.get("floorSize") or {}).get("value")),
        rooms=int(beds) if to_float(beds) is not None else (max(0, int(rooms) - 1) if to_float(rooms) is not None else None),
        floor=str(item["floorLevel"]) if item.get("floorLevel") not in (None, "") else None,
        address=" ".join(x for x in [addr.get("postalCode") or "", (addr.get("addressLocality") or "").title()] if x),
        district=district_for(ville, desc[:400]),
        image=imgs[0] if isinstance(imgs, list) and imgs else (imgs if isinstance(imgs, str) else ""),
        description=desc, features=detect_features(desc),
        published=str(d.get("datePosted") or "")[:19], fiche=fiche,
    )


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    pages = list(scfg.get("pages_ville") or [])
    if not pages:
        dep = scfg.get("chemin") or _DEPARTEMENTS.get(str(ville.get("code_postal") or "")[:2])
        if not dep:
            raise ValueError(f"Lamy : département inconnu pour « {ville['nom']} » (réglez sources.{NAME}.chemin)")
        print("    pages de la ville…")
        pages = city_pages(session.get_html(f"{ROOT}/{dep}", label=f"{NAME}-dep"), ville)
    out: list[Listing] = []
    seen: set[str] = set()
    for base in pages:
        for page in range(1, int(scfg.get("max_pages", 3)) + 1):
            print(f"    {base.rsplit('/', 1)[-1]} page {page}…")
            html = session.get_html(base if page == 1 else f"{base}?page={page}", label=f"{NAME}-{page}")
            items = [l for l in parse_page(html, ville, scfg.get("types")) if l.source_id not in seen] if html else []
            seen.update(l.source_id for l in items)
            out += items
            if not html or f"?page={page + 1}" not in html:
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
    """The listing's page: gone (404, sent elsewhere) or its offer no longer in stock."""
    session._pause()
    r = session.s.get(url, timeout=session.timeout)
    if r.status_code in (404, 410):
        return False
    if r.status_code in (401, 403, 429):
        raise SourceBlocked(f"HTTP {r.status_code}")
    if not r.ok:
        return None
    if sid.lower() not in r.url.lower():
        return False
    d = _listing_ld(r.text)
    if not d:
        return None
    offer = (d.get("mainEntity") or {}).get("offers") or {}
    return "InStock" in str(offer.get("availability") or "InStock")
