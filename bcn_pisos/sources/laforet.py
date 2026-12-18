"""Laforêt (France): the JSON API its own site calls (/api/immo/properties), filtered by city
(INSEE code), rent and number of pièces, newest first. The results cut the description; the
listing's own record (/api/immo/properties/<id>) gives it whole, with charges, deposit, fees and
energy rating, read for new listings only."""
from __future__ import annotations

import html as htmlmod
import re
from datetime import datetime, timezone

import requests

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, to_float
from ..villes import district_for

NAME = "laforet"
LABEL = "Laforêt"
PAYS = "fr"
BASE = "https://www.laforet.com"
API = BASE + "/api/immo/properties"
PER_PAGE = 15

_TYPES = {"apartment": "appartement", "house": "maison"}


def params(crit: dict, ville: dict, page: int, types: str = "apartment") -> dict:
    p = {"transaction": "rent", "types": types, "cities": str(ville["code_insee"])}
    # the site's rent filter is on the rent before charges: the criteria then check the total
    if crit.get("prix_max"):
        p["max"] = int(crit["prix_max"])
    if crit.get("prix_min"):
        p["min"] = int(crit["prix_min"])
    if crit.get("chambres_min"):          # "pièces", at least (T2 = 2 pièces = 1 bedroom)
        p["rooms"] = int(crit["chambres_min"]) + 1
    if page > 1:
        p["page"] = page
    return p


def _date(ts) -> str:
    f = to_float(ts)
    if not f:
        return ""
    return datetime.fromtimestamp(f, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _text(raw: str | None) -> str:
    t = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    t = htmlmod.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", t).strip()


def to_listing(a: dict, ville: dict) -> Listing | None:
    rid = a.get("immo_id")
    if not rid:
        return None
    addr = a.get("address") or {}
    agency = a.get("agency") or {}
    desc = _text(a.get("description"))
    title = clean(a.get("editorial_title") or "")
    pieces = to_float(a.get("rooms"))
    rooms = a.get("bedrooms")
    if rooms is None and pieces is not None:
        rooms = max(0, int(pieces) - 1)
    if not title:
        kind = _TYPES.get(a.get("type"), a.get("type_label") or "logement")
        t = "studio" if pieces == 1 else f"T{int(pieces)}" if pieces else ""
        title = " ".join(x for x in [kind.capitalize(), t, f"{a['surface']:g} m²" if a.get("surface") else ""] if x)
    street = clean(addr.get("street") or "")
    feats = detect_features(f"{title} {desc}")
    for flag, name in (("is_furnished", "meublé"), ("has_lift", "ascenseur"), ("terraces", "terrasse"),
                       ("balconies", "balcon"), ("has_swimming_pool", "piscine"), ("parkings", "parking"),
                       ("garages", "parking")):
        if a.get(flag) and name not in feats:
            feats.append(name)
    coloc = re.search(r"\bcolocation\b|^chambre\b", f"{title}\n{desc[:200]}", re.I | re.M)
    if coloc:              # a room in a shared flat, priced per room
        return None
    fiche = [x for x in [
        "Meublé" if a.get("is_furnished") else "",
        "Ascenseur" if a.get("has_lift") else "",
        f"Publiée le {_date(a['first_publication'])[:10]}" if a.get("first_publication") else "",
        "Exclusivité" if a.get("is_favoriz") else "",
        f"Agence {agency['name']}" if agency.get("name") else "Agence Laforêt",
    ] if x]
    photos = a.get("photos") or []
    path = a.get("path") or ""
    return Listing(
        source=NAME,
        source_id=str(rid),
        url=a.get("url") or (BASE + path if path.startswith("/") else f"{BASE}/"),
        title=title,
        price=to_float(a.get("price")),
        size=to_float(a.get("surface")),
        rooms=int(rooms) if rooms is not None else None,
        bathrooms=int((a.get("bathrooms") or 0) + (a.get("water_rooms") or 0)) or None,
        floor=str(a["floor"]) if a.get("floor") is not None else None,
        address=", ".join(x for x in [street, " ".join(y for y in [addr.get("postcode") or "",
                                                                     (addr.get("city") or "").title()] if y)] if x),
        district=district_for(ville, title, street, desc[:400]),
        lat=to_float(a.get("lat")), lon=to_float(a.get("lng")),
        image=next((p for p in photos if isinstance(p, str)), ""),
        description=desc,
        features=feats,
        published=_date(a.get("first_publication")),
        fiche=fiche,
    )


def _eur(v) -> str:
    f = to_float(v)
    return f"{f:,.0f} €".replace(",", " ") if f is not None else ""


def parse_detail(d: dict) -> tuple[str, list[str]]:
    """Full description and facts of one listing's own record."""
    d = d.get("data", d) if isinstance(d, dict) else {}
    if not d.get("immo_id"):
        return "", []
    agency = d.get("agency") or {}
    charges = d.get("provision_charges") or d.get("package_charges") or d.get("charges")
    fiche = [x for x in [
        f"Loyer hors charges : {_eur(d.get('base_rent') or d.get('rent'))}" if d.get("base_rent") or d.get("rent") else "",
        f"Charges : {_eur(charges)}" + (" (provision)" if d.get("provision_charges") else
                                        " (forfait)" if d.get("package_charges") else "") if charges else "",
        f"Dépôt de garantie : {_eur(d['deposit'])}" if d.get("deposit") else "",
        f"Honoraires : {_eur(d['fees_tenant_amount'])}" if d.get("fees_tenant_amount") else "",
        f"État des lieux : {_eur(d['fees_state_of_play_tenant_amount'])}" if d.get("fees_state_of_play_tenant_amount") else "",
        "Loyer encadré" + (f" (loyer de référence majoré : {_eur(d['rent_increased'])})" if d.get("rent_increased") else "")
        if d.get("is_rent_framed_area") else "",
        f"Complément de loyer : {_eur(d['rent_supplement'])}" if d.get("rent_supplement") else "",
        f"DPE : {d['dpe_level']}" + (f" ({d['dpe_value']} kWh/m²/an)" if d.get("dpe_value") else "") if d.get("dpe_level") else "",
        f"GES : {d['ges_level']}" if d.get("ges_level") else "",
        f"Étage : {d['floor']}" + (f" sur {d['floors']}" if d.get("floors") else "") if d.get("floor") is not None else "",
        "Ascenseur" if d.get("has_lift") else "",
        "Meublé" if d.get("is_furnished") else "Non meublé" if d.get("is_furnished") is False else "",
        f"Chauffage : {d['heating_type_label']}" if d.get("heating_type_label") else "",
        f"Construit en {d['year_of_construction']}" if d.get("year_of_construction") else "",
        "Location saisonnière" if d.get("is_seasonal_rental") else "",
        f"Publiée le {_date(d['first_publication'])[:10]}" if d.get("first_publication") else "",
        f"Agence {agency['name']}" if agency.get("name") else "",
    ] if x]
    return _text(d.get("description"))[:8000], fiche


TRI_DATE = True     # the site's default order, "les derniers biens": recent listings first


def _get(session, url: str, params: dict | None = None) -> requests.Response:
    session._pause()
    r = session.s.get(url, params=params, timeout=session.timeout,
                      headers={"Accept": "application/json", "Referer": BASE + "/"})
    if r.status_code in (401, 403, 429):
        raise SourceBlocked(f"le site a refusé la requête (HTTP {r.status_code})")
    return r


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    out: list[Listing] = []
    for page in range(1, int(scfg.get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        r = _get(session, API, params(cfg["recherche"], ville, page, scfg.get("types") or "apartment"))
        r.raise_for_status()
        data = r.json()
        ads = data.get("data") or []
        out += [l for l in (to_listing(a, ville) for a in ads) if l]
        pag = (data.get("meta") or {}).get("pagination") or {}
        if len(ads) < PER_PAGE or page >= int(pag.get("total_pages") or 0):
            break
    return out


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own record of new listings (the results cut the description)."""
    n = 0
    for uid, sid, _ in store.missing_details(NAME, limit):
        try:
            r = _get(session, f"{API}/{sid}")
        except SourceBlocked:
            break
        except Exception:      # network trouble: try again at the next search
            continue
        if r.status_code not in (200, 404, 410):
            continue
        desc, fiche = parse_detail(r.json()) if r.status_code == 200 else ("", [])
        store.save_details(uid, desc, fiche)   # saved even when empty (listing gone): not read again
        n += bool(desc)
    return n


def is_online(session, sid: str, url: str) -> bool | None:
    """The listing's own record: gone once the flat is let or withdrawn."""
    try:
        r = _get(session, f"{API}/{sid}")
    except requests.RequestException:
        return None
    if r.status_code in (404, 410):
        return False
    if not r.ok:
        return None
    try:
        d = r.json()
    except ValueError:
        return None
    d = d.get("data", d) if isinstance(d, dict) else {}
    return bool(d.get("immo_id"))
