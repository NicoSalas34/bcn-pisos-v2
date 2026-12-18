"""Applies the search criteria from config.yaml to scraped listings."""
from __future__ import annotations

import re
from collections import Counter

from .models import Listing
from .parsing import normalize

_SEASONAL = re.compile(
    r"temporada|temporal\b|temporales|corta estancia|media estancia|estancias? cortas?|"
    r"short[ -]term|mid[ -]term|por meses|lloguer de temporada|"
    r"location saisonni|location de vacances|[àa] la semaine|[àa] la nuit[ée]e|par nuit[ée]e|"
    r"courte dur[ée]e|bail (?:de )?(?:courte|moins d.un an)", re.I)


# furnished stays of a few months, often with service fees: they advertise on the portals too,
# by name or with their own templates
_PLATFORMS = {"spotahome": "Spotahome", "housinganywhere": "HousingAnywhere", "housing anywhere": "HousingAnywhere",
              "uniplaces": "Uniplaces", "flatio": "Flatio", "blueground": "Blueground", "studapart": "Studapart",
              "inlife": "Inlife", "nestpick": "Nestpick"}
_PLATFORM = re.compile("|".join(re.escape(k) for k in _PLATFORMS), re.I)
_TEMPLATES = [(re.compile(r"\bref(?:erencia)?\s*:?\s*ut\d{5,}|ofrece un espacio habitable (?:no )?amueblado de \?\?", re.I),
               "HousingAnywhere"),
              (re.compile(r"reservas [ey] inquietudes|enlace adicional|t[ée]rminos y condiciones de alojamiento", re.I),
               "Uniplaces")]
_SHORT_TEXT = re.compile(r"temporary rental|short[ -]term|mid[ -]term|alquiler de tempora|uso (?:exclusivo )?(?:ocio|recreativo|"
                         r"vacacional)|documento de temporalidad|m[áa]ximo 11 meses|flex[ -]living", re.I)
# what the AI says of a listing that is not a long-term rental
_SHORT_IA = re.compile(r"(?<!non )(?<!pas )temporaire|court terme|courte dur[ée]e|moyenne dur[ée]e|s[ée]jours? meubl|saisonni|"
                       r"temporada|bail mobilit", re.I)


def short_term(d: dict) -> str | None:
    """Why a listing (as in the dashboard) looks like a short or mid-term stay: the platform that
    offers it (Spotahome...), or "court terme" when the AI says so; None for a normal rental."""
    text = " ".join(str(d.get(k) or "") for k in ("title", "description", "url"))
    text += " " + " ".join(map(str, d.get("fiche") or []))
    m = _PLATFORM.search(text)
    if m:
        return _PLATFORMS[m.group(0).lower()]
    for rx, name in _TEMPLATES:
        if rx.search(text):
            return name
    if _SHORT_TEXT.search(text):
        return "court terme"
    ia = d.get("ia") or {}
    if _SHORT_IA.search(" ".join([str(ia.get("resume") or ""), *map(str, ia.get("alertes") or [])])):
        return "court terme"
    return None


# someone looking for a flat (Milanuncios mixes them with the offers)
_DEMAND = re.compile(r"^\W*(?:urgente\W*)?(?:busco|buscamos|se busca|estoy buscando|estamos buscando|necesito|"
                     r"je cherche|recherche (?:un |une )?(?:appartement|logement|studio|t\d))\b"
                     r"|\b(?:pareja|familia|chica|chico)\b[^.]{0,30}\bbusca", re.I)


def is_demand(l: Listing) -> bool:
    return bool(_DEMAND.search(l.title or "") or _DEMAND.search((l.description or "")[:120]))


def is_seasonal(l: Listing) -> bool:
    return l.seasonal or bool(_SEASONAL.search(f"{l.title} {l.description}"))


def too_far(l: Listing, trajet: dict | None) -> bool:
    """Only when `trajet.exclure_au_dela` is set, and only for a position given by the site."""
    if not trajet or not trajet.get("exclure_au_dela") or l.lat is None or l.lon is None:
        return False
    from .geo import estimate_minutes, km_between
    return estimate_minutes(km_between(l.lat, l.lon, trajet["lat"], trajet["lon"])) > trajet["minutes_max"]


def apply_criteria(listings: list[Listing], crit: dict) -> tuple[list[Listing], Counter]:
    kept: list[Listing] = []
    dropped: Counter = Counter()
    districts = {normalize(d) for d in crit.get("districts") or []}
    banned = [normalize(w) for w in crit.get("mots_exclus") or [] if w]

    for l in listings:
        if l.price is None:
            dropped["prix inconnu"] += 1
            continue
        if crit.get("prix_max") and l.price > crit["prix_max"]:
            dropped["trop cher"] += 1
            continue
        if crit.get("prix_min") and l.price < crit["prix_min"]:
            dropped["prix trop bas"] += 1
            continue
        if crit.get("chambres_min") and l.rooms is not None and l.rooms < crit["chambres_min"]:
            dropped["pas assez de chambres"] += 1
            continue
        if crit.get("chambres_max") is not None and l.rooms is not None and l.rooms > crit["chambres_max"]:
            dropped["trop de chambres"] += 1
            continue
        if crit.get("surface_min") and l.size is not None and l.size < crit["surface_min"]:
            dropped["trop petit"] += 1
            continue
        if districts:
            if l.district:
                if normalize(l.district) not in districts:
                    dropped["hors districts"] += 1
                    continue
            elif not crit.get("garder_district_inconnu", True):
                dropped["district inconnu"] += 1
                continue
        if crit.get("exiger_photo") and not l.image:
            dropped["sans photo"] += 1
            continue
        if is_demand(l):
            dropped["demande de location"] += 1
            continue
        if crit.get("exclure_location_temporaire", True) and is_seasonal(l):
            dropped["location temporaire"] += 1
            continue
        text = normalize(f"{l.title} {l.description}")
        if any(w in text for w in banned):
            dropped["mot exclu"] += 1
            continue
        kept.append(l)
    return kept, dropped


def dedupe_within_source(listings: list[Listing]) -> list[Listing]:
    seen: dict[str, Listing] = {}
    for l in listings:
        seen.setdefault(l.uid, l)
    return list(seen.values())
