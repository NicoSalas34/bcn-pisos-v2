"""Foncia (France): the search API its own site calls (fnc-api.prod.fonciatech.net), which
returns the agency's listings with their full description."""
from __future__ import annotations

import re

from ..models import Listing
from ..parsing import detect_features, normalize, to_float
from ..villes import district_for

NAME = "foncia"
PAYS = "fr"
BASE = "https://fr.foncia.com"
API = "https://fnc-api.prod.fonciatech.net/annonces/annonces/search"
PER_PAGE = 30


def city_slug(ville: dict) -> str:
    """Foncia names a city "<name>-<département>", e.g. montpellier-34."""
    name = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
    dep = str(ville.get("code_postal") or "")[:2]
    return f"{name}-{dep}" if dep else name


def to_listing(a: dict, ville: dict) -> Listing | None:
    ref = a.get("reference")
    if not ref:
        return None
    pieces = a.get("nbPiece")
    rooms = max(0, int(pieces) - 1) if to_float(pieces) is not None else None
    surf = a.get("surface") or {}
    size = to_float(surf.get("habitable") or surf.get("totale")) if isinstance(surf, dict) else to_float(surf)
    loc = a.get("localisation") or {}
    desc = (a.get("description") or "").strip()
    titles = a.get("titles") or {}
    medias = a.get("mediasCDN") or a.get("medias") or []
    img = next((m if isinstance(m, str) else (m.get("url") or "") for m in medias), "")
    fiche = [x for x in [
        f"DPE : {a['noteConsoEnergie']}" if a.get("noteConsoEnergie") else "",
        f"GES : {a['noteEmissionGES']}" if a.get("noteEmissionGES") else "",
        f"Publiée le {str(a['datePublication'])[:10]}" if a.get("datePublication") else "",
        "Agence Foncia",
    ] if x]
    return Listing(
        source=NAME,
        source_id=str(ref),
        url=BASE + a["canonicalUrl"] if str(a.get("canonicalUrl", "")).startswith("/") else (a.get("canonicalUrl") or f"{BASE}/"),
        title=titles.get("main") or titles.get("description") or "",
        price=to_float(a.get("loyer")),
        size=size,
        rooms=rooms,
        address=" ".join(x for x in [loc.get("codePostal") or "", loc.get("ville") or ""] if x),
        district=district_for(ville, desc[:400], titles.get("description") or ""),
        image=img,
        description=desc,
        features=detect_features(desc),
        published=str(a.get("datePublication") or "")[:19],
        fiche=fiche,
    )


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"][NAME]
    ville = cfg["ville"]
    slug = scfg.get("chemin") or city_slug(ville)
    out: list[Listing] = []
    for page in range(1, int(scfg.get("max_pages", 4)) + 1):
        print(f"    page {page}…")
        session._pause()
        r = session.s.post(API, timeout=session.timeout,
                           headers={"Origin": BASE, "Referer": BASE + "/"},
                           json={"type": "location", "expandNearby": False, "size": PER_PAGE, "page": page,
                                 "filters": {"localities": {"slugs": [slug]},
                                             "typesBien": scfg.get("types") or ["appartement"]}})
        r.raise_for_status()
        data = r.json()
        ads = data.get("annonces") or []
        out += [l for l in (to_listing(a, ville) for a in ads) if l]
        if len(ads) < PER_PAGE or page * PER_PAGE >= int(data.get("total") or 0):
            break
    return out
