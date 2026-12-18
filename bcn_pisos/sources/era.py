"""ERA Immobilier (France): the city's rental page (/location-appartement/<région>/<dép>/<ville>),
an Angular page whose "ng-state" JSON holds the listings exactly as the site's own API gives
them: full description, price charges comprises, position, floor, energy rating, agency.
The own page of new listings (same JSON) adds charges, deposit, agency fees and GES.

The API host itself (api.eraimmobilier.com) is closed to robots, and /louer is too: only these
public pages are read. They list the newest first after the agencies' exclusive listings."""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, to_float
from ..villes import district_for

NAME = "era"
PAYS = "fr"
BASE = "https://www.eraimmobilier.com"

# code INSEE → the city's path on the site (ERA's own ids; another city: copy the path of its
# page "location appartement à <ville>" into sources.era.chemin)
_CHEMINS = {"34172": "occitanie-15/herault-39/montpellier-23269"}


def search_url(chemin: str, page: int, type_: str = "appartement") -> str:
    url = f"{BASE}/location-{type_}/{chemin.strip('/')}"
    return url if page == 1 else f"{url}?page={page}"


def ng_state(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    sc = soup.find("script", id="ng-state")
    try:
        return json.loads(sc.string) if sc and sc.string else {}
    except ValueError:
        return {}


def _eur(v) -> str:
    f = to_float(v)
    return (f"{f:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " €") if f else ""


_CRITERES = (("critere_ascenseur", "ascenseur"), ("critere_balcon", "balcon"), ("critere_terrasse", "terrasse"),
             ("critere_garage", "garage"), ("critere_cave", "cave"), ("critere_jardin", "jardin"),
             ("critere_piscine", "piscine"))


def to_listing(a: dict, ville: dict) -> Listing | None:
    """One listing from the site's JSON (search result or listing page)."""
    rid = a.get("id")
    if not rid or str(a.get("type_annonce") or "Location").lower() != "location":
        return None
    desc = (a.get("descriptif") or "").strip()
    geo = a.get("geoloc") or {}
    beds = a.get("nb_chambres")
    pieces = a.get("nb_pieces")
    # "pièces" first (T2 = 2 pièces = 1 bedroom): some studios are given "1 p., 1 ch."
    rooms = max(0, int(pieces) - 1) if to_float(pieces) else (int(beds) if to_float(beds) is not None else None)
    agence = a.get("agence") or {}
    feats = detect_features(desc)
    for key, name in _CRITERES:
        if a.get(key) and name not in feats:
            feats.append(name)
    etage = a.get("etage")
    baths = int(a.get("nb_salle_bain") or 0) + int(a.get("nb_salle_eau") or 0)
    fiche = [x for x in [
        f"Charges : {_eur(a['charges'])}" if to_float(a.get("charges")) else "",
        f"Loyer hors charges : {_eur(a['loyer_base'])}" if to_float(a.get("loyer_base")) else "",
        f"Dépôt de garantie : {_eur(a['depot_garantie'])}" if to_float(a.get("depot_garantie")) else "",
        f"Honoraires : {_eur(a['honoraires'])}" if to_float(a.get("honoraires")) else "",
        f"DPE : {a['bilan_dpe']}" if a.get("bilan_dpe") else "",
        f"GES : {a['bilan_ges']}" if a.get("bilan_ges") else "",
        f"Étage : {etage}" if etage not in (None, "") else "",
        "Ascenseur" if a.get("ascenseur") or a.get("critere_ascenseur") else "",
        "Loyer encadré" + (f" (loyer de référence majoré : {_eur(a['loyer_ref_majore'])})"
                           if to_float(a.get("loyer_ref_majore")) else "")
        if a.get("affichage_encadrement_loyer") else "",
        f"Publiée le {a['date_publication']}" if a.get("date_publication") else "",
        f"Réf. {a['reference']}" if a.get("reference") else "",
        f"Agence {clean(agence['enseigne']).title()}" if agence.get("enseigne") else "Agence ERA",
    ] if x]
    imgs = (a.get("images") or {}).get("big") or a.get("photo") or []
    place = " ".join(x for x in [str(a.get("code_postal") or ""), (a.get("ville") or "").title()] if x)
    kind = a.get("type_bien") or "Appartement"
    t = "studio" if rooms == 0 else f"T{rooms + 1}" if rooms is not None else ""
    title = " ".join(x for x in [kind, t, f"{int(a['surface_habitable'])} m²" if a.get("surface_habitable") else "",
                                 f"— {place}" if place else ""] if x)
    return Listing(
        source=NAME, source_id=str(rid), url=f"{BASE}/annonces/{rid}", title=title,
        price=to_float(a.get("prix")), size=to_float(a.get("surface_habitable")) or None, rooms=rooms,
        bathrooms=baths or None,
        floor=str(etage) if etage not in (None, "") else None,
        address=place, district=district_for(ville, desc[:400]),
        lat=to_float(geo.get("lat")), lon=to_float(geo.get("lng")),
        geo_precision="" if str(a.get("precision_geoloc") or "1") == "1" else "quartier",
        image=imgs[0] if imgs else "", description=desc, features=feats,
        published=str(a.get("created_at") or a.get("date_publication") or "")[:19], fiche=fiche,
    )


def parse_page(html: str, ville: dict) -> tuple[list[Listing], dict]:
    """The listings of one results page, and the search's "meta" (page, per_page, total)."""
    state = ng_state(html)
    for key, val in state.items():
        if "/annonces/search" in key and isinstance(val, dict) and "meta" in val:
            ads = val.get("data") or []
            return [l for l in (to_listing(a, ville) for a in ads) if l], val.get("meta") or {}
    return [], {}


def parse_detail_listing(html: str, ville: dict) -> Listing | None:
    """The listing of its own page (adds charges, deposit, fees and GES)."""
    for key, val in ng_state(html).items():
        if re.search(r"/annonces/\d+$", key) and isinstance(val, dict) and isinstance(val.get("data"), dict):
            return to_listing(val["data"], ville)
    return None


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    chemin = scfg.get("chemin") or _CHEMINS.get(str(ville.get("code_insee") or ""))
    if not chemin:
        raise ValueError(f"ERA : chemin inconnu pour « {ville['nom']} » (réglez sources.{NAME}.chemin, "
                         "ex. occitanie-15/herault-39/montpellier-23269)")
    out: list[Listing] = []
    seen: set[str] = set()
    for type_ in scfg.get("types") or ["appartement"]:
        for page in range(1, int(scfg.get("max_pages", 3)) + 1):
            print(f"    {type_} page {page}…")
            html = session.get_html(search_url(chemin, page, type_), label=f"{NAME}-{page}")
            items, meta = parse_page(html, ville) if html else ([], {})
            if int(meta.get("page") or page) != page:      # the page number was not taken into account
                break
            items = [l for l in items if l.source_id not in seen]
            if not items:
                break
            seen.update(l.source_id for l in items)
            out += items
            if page * int(meta.get("per_page") or 10) >= int(meta.get("total") or 0):
                break
    return out


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of new listings: charges, deposit, agency fees, GES."""
    n = 0
    for uid, sid, url in store.missing_details(NAME, limit):
        try:
            html = session.get_html(url or f"{BASE}/annonces/{sid}", label=f"{NAME}-fiche")
        except SourceBlocked:
            break
        except Exception:
            continue
        l = parse_detail_listing(html, cfg["ville"]) if html else None
        store.save_details(uid, l.description if l else "", l.fiche if l else [])
        n += bool(l and l.description)
    return n


def is_online(session, sid: str, url: str) -> bool | None:
    """The listing's own page: 404, or no listing in its data, once let or withdrawn."""
    session._pause()
    r = session.s.get(url or f"{BASE}/annonces/{sid}", timeout=session.timeout)
    if r.status_code in (404, 410):
        return False
    if r.status_code in (401, 403, 429):
        raise SourceBlocked(f"HTTP {r.status_code}")
    if not r.ok:
        return None
    state = ng_state(r.text)
    if not state:
        return None
    for key, val in state.items():
        if key.endswith(f"/annonces/{sid}"):
            data = val.get("data") if isinstance(val, dict) else None
            return bool(data) and not data.get("date_vente")
    return False
