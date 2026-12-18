"""Bien'ici (France): the JSON its own search page loads (realEstateAds.json). Listings from
agencies (Foncia, Laforêt, Citya, Orpi, Century 21...) and private owners, with the full
description, position, charges, deposit, agency fees and energy rating."""
from __future__ import annotations

import json
import re

from ..models import Listing
from ..parsing import clean, detect_features, furnished_status, to_float
from ..villes import district_for

NAME = "bienici"
PAYS = "fr"
BASE = "https://www.bienici.com"
API = BASE + "/realEstateAds.json"
SUGGEST = "https://res.bienici.com/suggest.json"
PER_PAGE = 24

_TYPES = {"flat": "appartement", "house": "maison"}


def zone_ids(session, ville: dict) -> list[str]:
    """Bien'ici's id for the city (its own search box's suggestions)."""
    r = session.s.get(SUGGEST, params={"q": ville.get("geocodage") or ville["nom"]}, timeout=session.timeout)
    r.raise_for_status()
    found = [z for z in r.json() if z.get("type") == "city"]
    insee = str(ville.get("code_insee") or "")
    cp = str(ville.get("code_postal") or "")
    for z in found:
        if (insee and insee in (z.get("insee_codes") or [z.get("insee_code")])) or (cp and cp in (z.get("postalCodes") or [])):
            return z["zoneIds"]
    if found:
        return found[0]["zoneIds"]
    raise ValueError(f"Bien'ici ne connaît pas la ville « {ville['nom']} »")


def filters(crit: dict, zones: list[str], page: int, types: list[str]) -> dict:
    f = {"size": PER_PAGE, "from": (page - 1) * PER_PAGE, "page": page, "filterType": "rent",
         "propertyType": types, "sortBy": "publicationDate", "sortOrder": "desc",
         "onTheMarket": [True], "zoneIdsByTypes": {"zoneIds": zones}}
    if crit.get("prix_max"):
        f["maxPrice"] = int(crit["prix_max"])
    if crit.get("prix_min"):
        f["minPrice"] = int(crit["prix_min"])
    if crit.get("surface_min"):
        f["minArea"] = int(crit["surface_min"])
    # Bien'ici counts "pièces" (T2 = 2 pièces = 1 bedroom)
    if crit.get("chambres_min"):
        f["minRooms"] = int(crit["chambres_min"]) + 1
    if crit.get("chambres_max") is not None:
        f["maxRooms"] = int(crit["chambres_max"]) + 1
    return f


def _eur(v) -> str:
    return f"{int(round(v))} €" if to_float(v) is not None else ""


def to_listing(ad: dict, ville: dict) -> Listing | None:
    rid = ad.get("id")
    if not rid:
        return None
    blur = ad.get("blurInfo") or {}
    pos = blur.get("position") or blur.get("centroid") or {}
    lat, lon, precision = to_float(pos.get("lat")), to_float(pos.get("lon")), ""
    if blur.get("type") == "cityOrArrondissement":       # only the city is known
        lat = lon = None
    elif blur.get("type") != "exact":
        precision = "quartier"                           # a zone of a few hundred metres
    district = ad.get("district") or {}
    barri = clean(district.get("libelle") or "")
    if barri.lower() == clean(ad.get("city") or "").lower():
        barri = ""
    rooms = ad.get("bedroomsQuantity")
    if rooms is None and ad.get("roomsQuantity") is not None:
        rooms = max(0, int(ad["roomsQuantity"]) - 1)
    if ad.get("isStudio"):
        rooms = 0
    desc = re.sub(r"<br\s*/?>", "\n", ad.get("description") or "", flags=re.I)
    desc = re.sub(r"<[^>]+>", " ", desc).strip()
    kind = _TYPES.get(ad.get("propertyType"), "logement")
    t = "studio" if rooms == 0 else f"T{rooms + 1}" if rooms is not None else ""
    title = " ".join(x for x in [kind.capitalize(), t, "meublé" if ad.get("isFurnished") else "",
                                 f"{int(ad['surfaceArea'])} m²" if ad.get("surfaceArea") else "",
                                 f"— {barri}" if barri else ""] if x)
    feats = detect_features(desc)
    for flag, name in (("isFurnished", "meublé"), ("hasElevator", "ascenseur"), ("hasTerrace", "terrasse"),
                       ("hasPool", "piscine")):
        if ad.get(flag) and name not in feats:
            feats.append(name)
    fiche = [x for x in [
        f"Loyer hors charges : {_eur(ad['rentWithoutCharges'])}" if ad.get("rentWithoutCharges") else "",
        f"Charges : {_eur(ad['charges'])}" + (" (provision)" if ad.get("chargesMethod") == "advance" else
                                              " (forfait)" if ad.get("chargesMethod") == "flat-rate" else "")
        if ad.get("charges") else "",
        f"Dépôt de garantie : {_eur(ad['safetyDeposit'])}" if ad.get("safetyDeposit") else "",
        f"Honoraires d'agence : {_eur(ad['agencyRentalFee'])}" if ad.get("agencyRentalFee") else "",
        f"DPE : {ad['energyClassification']}" if ad.get("energyClassification") else "",
        f"GES : {ad['greenhouseGazClassification']}" if ad.get("greenhouseGazClassification") else "",
        "Loyer encadré" + (f" (loyer de référence majoré : {_eur(ad['maxReferenceRent'])})"
                           if ad.get("maxReferenceRent") else "") if ad.get("isSubjectToRentControl") else "",
        f"Étage : {ad['floor']}" if ad.get("floor") is not None else "",
        "Ascenseur" if ad.get("hasElevator") else "",
        f"Construit en {ad['yearOfConstruction']}" if ad.get("yearOfConstruction") else "",
        f"Disponible le {str(ad['availableDate'])[:10]}" if ad.get("availableDate") else "",
        "Particulier" if ad.get("accountType") == "particulier" else
        "Agence" if ad.get("accountType") == "agency" else "",
    ] if x]
    # the site's "meublé: non" only when the text says nothing (agencies often leave it unticked)
    if ad.get("isFurnished") is False and not furnished_status(title, desc):
        fiche.append("Non meublé")
    photos = ad.get("photos") or []
    return Listing(
        source=NAME,
        source_id=str(rid),
        url=f"{BASE}/annonce/{rid}",
        title=title,
        price=to_float(ad.get("price")),
        size=to_float(ad.get("surfaceArea")),
        rooms=int(rooms) if rooms is not None else None,
        bathrooms=int(ad.get("bathroomsQuantity") or ad.get("showerRoomsQuantity") or 0) or None,
        floor=str(ad["floor"]) if ad.get("floor") is not None else None,
        address=" ".join(x for x in [str(ad.get("postalCode") or ""), ad.get("city") or ""] if x),
        neighborhood=barri,
        district=district_for(ville, barri, desc[:300]),
        lat=lat, lon=lon, geo_precision=precision,
        image=next((p.get("url") or p.get("url_photo") for p in photos if isinstance(p, dict)), "") or "",
        description=desc,
        features=feats,
        published=str(ad.get("publicationDate") or "")[:19],
        fiche=fiche,
    )


TRI_DATE = True     # results newest first: the first page holds the new listings (veille)


def is_online(session, sid: str, url: str) -> bool | None:
    """The listing's own data: "onTheMarket" turns false once it is let or withdrawn."""
    session._pause()
    r = session.s.get(BASE + "/realEstateAd.json", params={"id": sid}, timeout=session.timeout)
    if r.status_code in (404, 410):
        return False
    if not r.ok:
        return None
    status = (r.json() or {}).get("status") or {}
    return bool(status.get("onTheMarket", True)) and not status.get("closedByUser")


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"][NAME]
    ville = cfg["ville"]
    zones = zone_ids(session, ville)
    types = scfg.get("types") or ["flat"]
    out: list[Listing] = []
    for page in range(1, int(scfg.get("max_pages", 5)) + 1):
        print(f"    page {page}…")
        session._pause()
        r = session.s.get(API, params={"filters": json.dumps(filters(cfg["recherche"], zones, page, types))},
                          timeout=session.timeout)
        r.raise_for_status()
        data = r.json()
        ads = data.get("realEstateAds") or []
        out += [l for l in (to_listing(a, ville) for a in ads) if l]
        if len(ads) < PER_PAGE or page * PER_PAGE >= int(data.get("total") or 0):
            break
    return out
