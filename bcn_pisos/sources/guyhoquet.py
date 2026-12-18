"""Guy Hoquet (France): the city's rental page (/location/appartements-<ville>-<code postal>,
24 listings a page, then /page/2...). Its Next.js data (self.__next_f) holds the listings shown:
rent charges included, surface, pièces, energy rating, photos. The listing's own page gives the
full description (JSON-LD) and the price details (charges, deposit, fees), read for new listings.

The site's search with filters (/recherche, /location?...) is closed to programs by its
robots.txt, so this reads the unfiltered city page: the criteria then filter price and size."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, normalize, to_float
from ..villes import district_for

NAME = "guyhoquet"
LABEL = "Guy Hoquet"
PAYS = "fr"
BASE = "https://www.guy-hoquet.com"
PER_PAGE = 24


def city_slug(ville: dict) -> str:
    name = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
    return f"{name}-{ville.get('code_postal') or ''}".strip("-")


def search_url(ville: dict, page: int, chemin: str | None = None) -> str:
    """e.g. /location/appartements-montpellier-34000, then .../page/2 (config `chemin`: the
    path, e.g. "location/appartements-montpellier-34000")."""
    url = f"{BASE}/{(chemin or 'location/appartements-' + city_slug(ville)).strip('/')}"
    return url if page == 1 else f"{url}/page/{page}"


def flight(html: str) -> str:
    """The page's React Server Components payload (the self.__next_f.push chunks)."""
    parts = []
    for m in re.finditer(r"self\.__next_f\.push\((\[.*?\])\)</script>", html, re.S):
        try:
            arr = json.loads(m.group(1))
        except ValueError:
            continue
        if len(arr) > 1 and isinstance(arr[1], str):
            parts.append(arr[1])
    return "".join(parts)


def _properties(data: str) -> list[dict]:
    """The listings of the page's result list (not the "similar" carousels)."""
    i = data.find('"listName":"seoListing"')
    if i < 0:
        i = data.find('"listName":')
    j = data.find('"properties":[', i if i >= 0 else 0)
    if j < 0:
        return []
    try:
        arr, _ = json.JSONDecoder().raw_decode(data, j + len('"properties":'))
    except ValueError:
        return []
    return [p for p in arr if isinstance(p, dict) and p.get("id")]


def _urls(data: str) -> dict[str, str]:
    """Listing id -> its path, from the list's own links."""
    out = {}
    for m in re.finditer(r'"(/agence/[a-z0-9-]+/location/[^"?#]+)"', data):
        path = m.group(1)
        mid = re.search(r"-([A-Z]{2}\d{3,}-[A-Za-z0-9]+)$", path)
        if mid:
            out.setdefault(mid.group(1), path)
    return out


def to_listing(p: dict, ville: dict, path: str = "") -> Listing | None:
    pid = p.get("id")
    if not pid:
        return None
    if not path:
        pieces = p.get("rooms")
        city = re.sub(r"[^a-z0-9]+", "-", normalize(p.get("city") or ville["nom"])).strip("-")
        path = f"/agence/{p.get('agencySlug')}/location/{p.get('type') or 'appartement'}-{pieces}-pieces-{city}-{p.get('postalCode')}-{pid}"
    pieces = to_float(p.get("rooms"))
    rooms = p.get("bedrooms")
    if rooms is None and pieces is not None:
        rooms = max(0, int(pieces) - 1)
    size = to_float(p.get("surface"))
    kind = (p.get("type") or "logement").capitalize()
    t = "studio" if pieces == 1 else f"T{int(pieces)}" if pieces else ""
    title = clean(p.get("title") or " ".join(x for x in [kind, t, f"{size:g} m²" if size else ""] if x))
    coords = p.get("coordinates") or {}
    fiche = [x for x in [
        f"DPE : {p['epc']}" if p.get("epc") else "",
        f"GES : {p['ges']}" if p.get("ges") else "",
        f"Étage : {p['floors']}" if p.get("floors") is not None else "",
        "Exclusivité" if p.get("exclusive") else "",
        "Agence Guy Hoquet " + p["agencySlug"].replace("-", " ").title() if p.get("agencySlug") else "Agence Guy Hoquet",
    ] if x]
    return Listing(
        source=NAME,
        source_id=str(pid),
        url=BASE + path,
        title=title,
        price=to_float(p.get("price")),
        size=size,
        rooms=int(rooms) if rooms is not None else None,
        floor=str(p["floors"]) if p.get("floors") is not None else None,
        address=" ".join(x for x in [str(p.get("postalCode") or ""), (p.get("city") or "").title()] if x),
        district=district_for(ville, title),
        lat=to_float(coords.get("lat")) if isinstance(coords, dict) else None,
        lon=to_float(coords.get("lng")) if isinstance(coords, dict) else None,
        image=p.get("image") or next(iter(p.get("images") or []), ""),
        fiche=fiche,
    )


def parse_page(html: str, ville: dict) -> list[Listing]:
    data = flight(html)
    urls = _urls(data)
    return [l for l in (to_listing(p, ville, urls.get(p["id"], "")) for p in _properties(data)) if l]


def _total(html: str) -> int:
    m = re.search(r'"resultsCount":(\d+)', flight(html))
    return int(m.group(1)) if m else 0


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description (JSON-LD) and the facts listed on one listing page."""
    soup = BeautifulSoup(html, "lxml")
    ld = {}
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            d = json.loads(s.string or "")
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("@type") == "RealEstateListing":
            ld = d
            break
    desc = (ld.get("description") or "").strip()
    facts = {}
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            facts.setdefault(clean(dt.get_text(" ", strip=True)), clean(dd.get_text(" ", strip=True)))
    fiche = []
    for label, name in (("Loyer hors charges", "Loyer hors charges"), ("Provision sur charges", "Charges"),
                        ("Charges mensuelles", "Charges"), ("Dépôt de garantie", "Dépôt de garantie"),
                        ("Honoraires à la charge du locataire", "Honoraires"),
                        ("Honoraires d'état des lieux", "État des lieux"),
                        ("Loyer de référence majoré", "Loyer de référence majoré"),
                        ("Complément de loyer", "Complément de loyer"), ("DPE", "DPE"), ("GES", "GES"),
                        ("Étage", "Étage"), ("Ascenseur", "Ascenseur"), ("Meublé", "Meublé"),
                        ("Chauffage", "Chauffage"), ("Année de construction", "Construit en")):
        v = facts.get(label)
        if not v or (name == "Complément de loyer" and re.match(r"0\D", v)):
            continue
        if any(f.startswith(name + " :") for f in fiche):
            continue
        v = v.replace("\xa0", " ").replace(" /mois", "")
        fiche.append(name if v == "Oui" and name in ("Ascenseur", "Meublé") else
                     "Non meublé" if name == "Meublé" and v == "Non" else
                     "" if v == "Non" else f"{name} : {v}")
    fiche = [f for f in fiche if f]
    if ld.get("datePosted"):
        fiche.append(f"Publiée le {str(ld['datePosted'])[:10]}")
    agent = ((ld.get("offers") or {}).get("offeredBy") or {}).get("name")
    if agent:
        fiche.append(agent)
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
        if len(items) < PER_PAGE or page * PER_PAGE >= _total(html):
            break
    return out


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of new listings (the results have no description)."""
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
