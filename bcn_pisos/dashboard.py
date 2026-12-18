"""Builds the HTML dashboard (a single self-contained file)."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .geo import km_between, travel
from .transports import principal_modes
from .parsing import DISTRICTS, furnished_status
from .sources import LABELS

TEMPLATE = Path(__file__).parent / "templates" / "dashboard.html"
# the first site is kept when a flat is on several: the one with the most complete listings first
SOURCE_ORDER = ["idealista", "fotocasa", "habitaclia", "pisos", "yaencontre", "milanuncios",
                "bienici", "seloger", "leboncoin", "pap", "figaro", "ouestfrance",
                "foncia", "orpi", "laforet", "century21", "citya", "guyhoquet", "era", "lamy", "courreau",
                "locservice"]


def group_duplicates(listings: list[dict]) -> list[dict]:
    """The same flat is often published on several sites: show it once.

    Two listings from different sites are merged when price (±2 %), surface
    (±2 m²) and rooms match and their districts, furnished or not and exact
    positions (1 km) do not contradict each other: a big landlord rents many
    alike flats, some furnished.
    """
    listings = sorted(listings, key=lambda d: (SOURCE_ORDER.index(d["source"])
                                               if d["source"] in SOURCE_ORDER else 9, d["first_seen"]))
    groups: list[dict] = []
    for d in listings:
        match = None
        for g in groups:
            if d["source"] in g["_sources"]:
                continue
            p, s = g["price"], g["size"]
            if not (p and d.get("price") and s and d.get("size")):
                continue
            if abs(p - d["price"]) > 0.02 * p or abs(s - d["size"]) > 2:
                continue
            if g.get("rooms") is not None and d.get("rooms") is not None and g["rooms"] != d["rooms"]:
                continue
            if g.get("district") and d.get("district") and g["district"] != d["district"]:
                continue
            if g.get("meuble") and d.get("meuble") and g["meuble"] != d["meuble"]:
                continue
            if g.get("lat") is not None and d.get("lat") is not None and not g.get("geo_precision") \
                    and not d.get("geo_precision") and km_between(g["lat"], g["lon"], d["lat"], d["lon"]) > 1:
                continue
            match = g
            break
        if match:
            match["_sources"].add(d["source"])
            match["also"].append({"source": d["source"], "url": d["url"], "price": d.get("price")})
            match["first_seen"] = min(match["first_seen"], d["first_seen"])
            if d.get("apparue") and (d["apparue"], not d.get("apparue_avant")) \
                    < (match.get("apparue") or "9", not match.get("apparue_avant")):
                match["apparue"], match["apparue_avant"] = d["apparue"], d.get("apparue_avant", False)
            if match.get("lat") is not None and match.get("geo_precision") and d.get("lat") is not None \
                    and not d.get("geo_precision"):
                match["lat"], match["lon"], match["geo_precision"] = d["lat"], d["lon"], ""   # exact beats approximate
            for key in ("lat", "lon", "image", "district", "neighborhood", "floor", "bathrooms", "transport", "par_ligne", "itineraire"):
                if not match.get(key) and d.get(key):
                    match[key] = d[key]
            # the same flat's text is often complete on one site and cut on another
            match["fiche_lue"] = match.get("fiche_lue") or d.get("fiche_lue")
            for key in ("description", "fiche"):
                if len(d.get(key) or "") > len(match.get(key) or ""):
                    match[key] = d[key]
            match["features"] = sorted(set(match.get("features") or []) | set(d.get("features") or []))
            if not match.get("meuble") and d.get("meuble"):
                match["meuble"] = d["meuble"]
        else:
            g = dict(d)
            g["_sources"] = {d["source"]}
            g["also"] = []
            groups.append(g)
    for g in groups:
        del g["_sources"]
    return groups


def appeared(d: dict, starts: dict) -> tuple[str, bool]:
    """When the listing went online: the site's publication date, else when it was first
    seen. (date, True) when only known to be before that date: already there the first
    time its site was read (`starts`: {source: first time a listing of it was seen})."""
    seen = d["first_seen"]
    pub = str(d.get("published") or "")[:19]
    if len(pub) >= 10 and pub[:4].isdigit() and pub <= seen:   # "later" than seen: a refresh date
        return pub, False
    first = starts.get(d["source"])
    if first and seen <= _plus_hours(first, 3):
        return seen, True
    return seen, False


def _plus_hours(iso: str, h: int) -> str:
    from datetime import timedelta
    try:
        return (datetime.fromisoformat(iso) + timedelta(hours=h)).isoformat(timespec="seconds")
    except ValueError:
        return iso


def prepare(listings: list[dict], last_run: dict | None, trajet: dict | None = None,
            ville: dict | None = None, reseau: dict | None = None, transports: dict | None = None,
            itineraires: dict | None = None) -> list[dict]:
    """Adds the derived fields (new, previous price, travel, nearest stop) and merges
    cross-site duplicates."""
    from .transports import by_line, near, principal_modes
    run_started = (last_run or {}).get("started", "")
    starts = (last_run or {}).get("debuts") or {}
    modes = principal_modes(transports)
    for d in listings:
        d["is_new"] = bool(run_started) and d["first_seen"] >= run_started
        d["apparue"], d["apparue_avant"] = appeared(d, starts)
        hist = [h["price"] for h in d.get("price_history", []) if h.get("price")]
        d["previous_price"] = hist[-2] if len(hist) >= 2 else None
        if trajet:
            d.update(travel(d, trajet, ville))
        d["meuble"] = furnished_status(d.get("title") or "", d.get("description") or "", d.get("fiche"))
        d["transport"] = near(d, reseau, ville, modes)
        d["par_ligne"] = by_line(d, reseau, ville)
        d["itineraire"] = itineraires(d) if itineraires else None
    return group_duplicates(listings)


def finish(g: dict, verdict: dict | None) -> dict:
    """What the page and the notifications both show: the AI's verdict, furnished or not
    (the AI read the whole listing: it beats the keyword rules), short-term or not."""
    from .filters import short_term
    g["ia"] = verdict
    g["meuble_auto"] = g.get("meuble") or ""
    if verdict and verdict.get("meuble") in ("meublé", "non meublé"):
        g["meuble"] = verdict["meuble"]
    g["court_terme"] = short_term(g)
    return g


def build(listings: list[dict], out_path: str | Path, last_run: dict | None,
          criteria: dict, demo: bool = False, trajet: dict | None = None,
          ia: dict | None = None, ia_etat: dict | None = None, ville: dict | None = None,
          reseau: dict | None = None, transports: dict | None = None, recherche_id: str | None = None,
          recherches: list[dict] | None = None, sources: list[str] | None = None, itineraires=None) -> Path:
    """`ia`: AI verdicts by uid (see ia.py); `ia_etat`: report of the last scoring;
    `ville`: the city (villes.py); `reseau`: its transport lines (transports.py);
    `recherches`: [{id, nom}] of all searches, for the city switcher."""
    grouped = prepare(listings, last_run, trajet, ville, reseau, transports, itineraires)
    for g in grouped:
        finish(g, (ia or {}).get(g["uid"]))
    payload = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "demo": demo,
        "run": last_run,
        "criteria": criteria,
        "trajet": trajet,
        "districts": list((ville or {}).get("quartiers") or {}) or DISTRICTS,
        "ville": {k: (ville or {}).get(k) for k in ("nom", "pays", "centre", "quartiers")} if ville else None,
        "recherche": recherche_id,
        "recherches": recherches or [],
        "reseau": _map_lines(reseau),
        "velos": _bike_stations(reseau),
        "transports": {"marche_max_min": (transports or {}).get("marche_max_min") or 10,
                       "types": (transports or {}).get("types") or [],
                       "principal": principal_modes(transports),
                       "exiger": bool((transports or {}).get("exiger"))} if reseau else None,
        "labels": {k: v for k, v in LABELS.items() if sources is None or k in sources},
        "listings": grouped,
        "ia": ia_etat,
    }
    blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", blob)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path


def _map_lines(reseau: dict | None) -> list[dict] | None:
    """The lines for the dashboard: bus routes are left out (hundreds of them, megabytes): the
    page asks the server for one when it is picked."""
    if not reseau:
        return None
    return [{"id": l["id"], "ref": l["ref"], "mode": l["mode"], "nom": l.get("nom") or l["ref"],
             "couleur": l["couleur"], "traces": [] if l["mode"] == "bus" else l["traces"],
             "a_charger": l["mode"] == "bus" and bool(l["traces"])}
            for l in reseau.get("lignes") or []]


def _bike_stations(reseau: dict | None) -> list:
    return [[s["lat"], s["lon"], s["nom"]] for s in (reseau or {}).get("arrets") or [] if s["mode"] == "velo"]
