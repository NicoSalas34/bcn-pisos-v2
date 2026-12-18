"""Real travel times to the search's destination (`trajet`), by public transport and by bike,
from Transitous (https://transitous.org): a free, community-run journey planner fed with the
operators' own timetables (TMB, FGC, Rodalies, TRAM, TaM…). No account or key.

Config, per search:
    trajet:
      nom: Bureau
      lat: 41.3870
      lon: 2.1700
      arrivee: "09:00"     # arrive by this time…
      jour: lundi          # …on this weekday (the next one)
    itineraires:
      actif: true
      max_par_recherche: 200   # requests per search (one per listing position, ~1 per second)
      jours_cache: 30          # a position's times are asked again after N days

The time kept is the shortest of the journeys that arrive by `arrivee` (the planner gives a few,
leaving at different times), from the listing's position: approximate when the site only gives
the neighbourhood.
"""
from __future__ import annotations

import json
import random
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from .config import resolve
from .geo import UA, position

API = "https://api.transitous.org/api/v5/plan"
TZ = {"es": "Europe/Madrid", "fr": "Europe/Paris"}
DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MODE_NAMES = {"SUBWAY": "métro", "METRO": "métro", "TRAM": "tram", "BUS": "bus", "COACH": "car",
              "RAIL": "train", "REGIONAL_RAIL": "train", "SUBURBAN": "train", "REGIONAL_FAST_RAIL": "train",
              "LONG_DISTANCE": "train", "HIGHSPEED_RAIL": "train", "FUNICULAR": "funiculaire",
              "AERIAL_LIFT": "téléphérique", "FERRY": "bateau", "CABLE_CAR": "téléphérique"}


def settings(cfg: dict) -> dict:
    return {"actif": True, "max_par_recherche": 200, "jours_cache": 30, **(cfg.get("itineraires") or {})}


def arrival(trajet: dict, pays: str, today: date | None = None) -> datetime:
    """The next `jour` (lundi…) at `arrivee` (09:00), local time, as UTC."""
    tz = ZoneInfo(TZ.get(pays, "Europe/Paris"))
    today = today or datetime.now(tz).date()
    day = DAYS.index(str(trajet.get("jour") or "lundi").lower()) if str(trajet.get("jour") or "lundi").lower() in DAYS else 0
    ahead = (day - today.weekday()) % 7 or 7          # never today: its morning may be gone
    h, m = (int(x) for x in str(trajet.get("arrivee") or "09:00").split(":")[:2])
    local = datetime.combine(today + timedelta(days=ahead), datetime.min.time(), tz).replace(hour=h, minute=m)
    return local.astimezone(timezone.utc)


def _signature(trajet: dict) -> str:
    """The destination and arrival time the cached times were computed for."""
    return f"{float(trajet['lat']):.5f},{float(trajet['lon']):.5f}@{trajet.get('jour') or 'lundi'} {trajet.get('arrivee') or '09:00'}"


def summarize(itin: dict) -> dict:
    legs = itin.get("legs") or []
    rides = [l for l in legs if l.get("mode") not in ("WALK", "BIKE", "CAR")]
    names = []
    for l in rides:
        mode = MODE_NAMES.get(l.get("mode"), str(l.get("mode") or "").lower())
        ref = l.get("routeShortName") or ""
        names.append(f"{mode} {ref}".strip())
    walk = sum(int(l.get("duration") or 0) for l in legs if l.get("mode") == "WALK")
    start = str(itin.get("startTime") or "")
    return {"minutes": round(int(itin["duration"]) / 60), "correspondances": max(0, len(rides) - 1),
            "marche_min": round(walk / 60), "trajet": " → ".join(names) or "à pied", "depart_utc": start}


def plan(lat: float, lon: float, trajet: dict, when: datetime, timeout: float = 30) -> dict:
    """{"tc": {minutes, correspondances, marche_min, trajet}, "velo": {minutes, km}} (None when unknown)."""
    r = requests.get(API, timeout=timeout, headers={"User-Agent": UA}, params={
        "fromPlace": f"{lat:.6f},{lon:.6f}", "toPlace": f"{float(trajet['lat']):.6f},{float(trajet['lon']):.6f}",
        "time": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "arriveBy": "true", "directModes": "WALK,BIKE"})
    r.raise_for_status()
    data = r.json()
    trips = [summarize(i) for i in data.get("itineraries") or [] if i.get("duration")]
    best = min(trips, key=lambda t: t["minutes"]) if trips else None
    velo = walk = None
    for d in data.get("direct") or []:
        modes = {l.get("mode") for l in d.get("legs") or []}
        if modes == {"BIKE"}:
            km = sum(float(l.get("distance") or 0) for l in d["legs"]) / 1000
            velo = {"minutes": round(int(d["duration"]) / 60), "km": round(km, 1)}
        elif modes == {"WALK"}:
            walk = round(int(d["duration"]) / 60)
    if walk is not None and (best is None or walk <= best["minutes"]):
        best = {"minutes": walk, "correspondances": 0, "marche_min": walk, "trajet": "à pied", "depart_utc": ""}
    return {"tc": best, "velo": velo}


class Cache:
    def __init__(self, cfg: dict):
        self.path = resolve(cfg, cfg["sortie"]["base"]).parent / f"itineraires_{cfg.get('_id') or 'ville'}.json"
        self.signature = _signature(cfg["trajet"]) if cfg.get("trajet") else ""
        self.entries: dict[str, dict] = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("signature") == self.signature:       # destination or time changed: start over
                    self.entries = data.get("entrees") or {}
            except ValueError:
                pass

    @staticmethod
    def key(lat: float, lon: float) -> str:
        return f"{lat:.4f},{lon:.4f}"                             # ~10 m

    def get(self, lat: float, lon: float) -> dict | None:
        return self.entries.get(self.key(lat, lon))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"signature": self.signature, "entrees": self.entries},
                                        ensure_ascii=False), encoding="utf-8")


def update(cfg: dict, listings: list[dict], log=print) -> int:
    """Asks the planner for the listings' positions not known yet (or too old). Returns the count."""
    trajet, st = cfg.get("trajet"), settings(cfg)
    if not trajet or not st["actif"] or trajet.get("lat") is None:
        return 0
    ville = cfg.get("ville") or {}
    cache = Cache(cfg)
    old = (datetime.now() - timedelta(days=int(st["jours_cache"]))).isoformat(timespec="seconds")
    todo: dict[str, tuple[float, float]] = {}
    for d in listings:
        lat, lon, _ = position(d, ville)
        if lat is None:
            continue
        e = cache.get(lat, lon)
        if e is None or e.get("date", "") < old:
            todo.setdefault(cache.key(lat, lon), (lat, lon))
    todo_list = list(todo.items())[:int(st["max_par_recherche"])]
    if not todo_list:
        return 0
    log(f"  Itinéraires : {len(todo_list)} trajets à calculer (transports en commun et vélo, Transitous)…")
    when = arrival(trajet, ville.get("pays") or "es")
    n = errors = 0
    for k, (lat, lon) in todo_list:
        try:
            res = plan(lat, lon, trajet, when)
        except (requests.RequestException, ValueError, KeyError) as exc:
            errors += 1
            if errors >= 5:
                log(f"  Itinéraires : le calculateur ne répond pas ({exc.__class__.__name__}), on réessaiera")
                break
            continue
        cache.entries[k] = {**res, "date": datetime.now().isoformat(timespec="seconds")}
        n += 1
        if n % 20 == 0:
            cache.save()
        time.sleep(1 + random.random())            # a free service: gently
    cache.save()
    log(f"  Itinéraires : {n} trajets calculés")
    return n


def lookup(cfg: dict):
    """A function giving a listing's times, for the dashboard and the AI (None if not known)."""
    if not cfg.get("trajet") or not settings(cfg)["actif"]:
        return None
    cache, ville, trajet = Cache(cfg), cfg.get("ville") or {}, cfg["trajet"]
    when = f"arrivée {trajet.get('arrivee') or '09:00'} un {trajet.get('jour') or 'lundi'}"

    def get(d: dict) -> dict | None:
        lat, lon, precision = position(d, ville)
        if lat is None:
            return None
        e = cache.get(lat, lon)
        return e and {"tc": e.get("tc"), "velo": e.get("velo"), "precision": precision, "quand": when}
    return get


def describe(it: dict | None) -> str:
    """One line for the AI prompt."""
    if not it or not (it.get("tc") or it.get("velo")):
        return ""
    when = it.get("quand") or "heure de pointe du matin"
    parts = []
    if it.get("tc"):
        t = it["tc"]
        parts.append(f"en transports en commun {t['minutes']} min ({t['trajet']}"
                     + (f", {t['correspondances']} correspondance{'s' if t['correspondances'] > 1 else ''}" if t["correspondances"] else "")
                     + f", dont {t['marche_min']} min à pied)")
    if it.get("velo"):
        parts.append(f"à vélo {it['velo']['minutes']} min ({it['velo']['km']} km)")
    approx = " Position de l'annonce approximative (quartier)." if it.get("precision") in ("quartier", "district") else ""
    return f"Trajet calculé jusqu'au travail ({when}) : " + " ; ".join(parts) + "." + approx
