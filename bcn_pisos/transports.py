"""Public transport near each listing: the city's metro / tram / train / bus lines, their stops
and the bike-share stations, from OpenStreetMap (Overpass API); for each listing, the nearest
stop and the walk to it, overall and line by line.

Config, per search:
    transports:
      types: [metro, tram, train, bus, velo]   # + funiculaire
      principal: [metro, tram, train]  # the modes of the "near a stop" filter (default: types
                                       # without bus and velo)
      marche_max_min: 10     # minutes on foot judged "near"
      exiger: true           # the dashboard filter on by default, and a criterion for the AI
      jours_cache: 30        # the network is downloaded again after N days

The walking time is an estimate from the straight-line distance (×1.3 for the streets, 4.8 km/h).
Long-distance services (AVE, Ouigo, Flixbus…) are left out: they are not daily transport.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import requests

from .config import resolve
from .geo import UA, km_between, position
from .parsing import normalize

# the main Overpass server, then public mirrors (the main one is often at capacity)
OVERPASS = ["https://overpass-api.de/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter"]
MODES = {"metro": ["subway"], "tram": ["tram"], "train": ["train", "light_rail"], "funiculaire": ["funicular"],
         "bus": ["bus", "trolleybus"], "velo": []}
LABELS = {"metro": "métro", "tram": "tram", "train": "train", "funiculaire": "funiculaire", "bus": "bus",
          "velo": "vélo partagé"}
ICONS = {"metro": "🚇", "tram": "🚊", "train": "🚆", "funiculaire": "🚠", "bus": "🚌", "velo": "🚲"}
SECONDARY = {"bus", "velo"}              # not in the default "near a stop" filter
VELO = "velo:Vélo"                       # the bike-share stations, as one pseudo-line
WALK_MIN_PER_KM = 1.3 * 60 / 4.8         # ≈ 16 min per straight-line km
LINE_KM_MAX = 2.0                        # by_line: lines farther than this are not "near"…
BUS_KM_MAX = 0.8                         # …and buses farther than ~13 min on foot
PALETTE = ["#2563eb", "#ea580c", "#16a34a", "#9333ea", "#dc2626", "#0891b2", "#ca8a04", "#db2777"]
_LONG_DISTANCE = re.compile(r"flixbus|\balsa\b|blablacar|ouigo|iryo|\bave\b|alvia|avlo|euromed|intercity|"
                            r"\btgv\b|intercit[eé]s|eurostar|lyria|nightjet|media distancia", re.I)

_memo: dict[str, dict] = {}


def cache_path(cfg: dict) -> Path:
    return resolve(cfg, cfg["sortie"]["base"]).parent / f"transports_{cfg.get('_id') or 'ville'}.json"


def principal_modes(tcfg: dict | None) -> list[str]:
    """The modes of the default "near a stop" filter: `principal`, else all but bus and bikes."""
    tcfg = tcfg or {}
    types = list(tcfg.get("types") or [])
    return list(tcfg.get("principal") or [t for t in types if t not in SECONDARY] or types)


def line_id(mode: str, ref: str) -> str:
    """Lines are named by mode and number: Montpellier's bus 1 is not its tram 1."""
    return f"{mode}:{ref}"


def line_ref(lid: str) -> str:
    return lid.split(":", 1)[1] if ":" in lid else lid


def _bbox(ville: dict) -> tuple[float, float, float, float]:
    lat0, lon0 = ville["centre"]
    r = float(ville.get("rayon_km") or 10)
    dlat, dlon = r / 111.0, r / (111.0 * math.cos(math.radians(lat0)))
    return lat0 - dlat, lon0 - dlon, lat0 + dlat, lon0 + dlon


def _thin(points: list[list[float]], min_m: float = 25) -> list[list[float]]:
    """Keeps a point every ~25 m: light enough for the dashboard, close enough for the map."""
    out = []
    for p in points:
        if not out or km_between(out[-1][0], out[-1][1], p[0], p[1]) * 1000 >= min_m:
            out.append([round(p[0], 5), round(p[1], 5)])
    if points and out[-1] != [round(points[-1][0], 5), round(points[-1][1], 5)]:
        out.append([round(points[-1][0], 5), round(points[-1][1], 5)])
    return out


def _clip(points: list[list[float]], box: tuple[float, float, float, float]) -> list[list[list[float]]]:
    """The parts of a trace inside the area (regional trains run far beyond the city)."""
    s, w, n, e = box
    parts, cur = [], []
    for p in points:
        if s <= p[0] <= n and w <= p[1] <= e:
            cur.append(p)
        elif cur:
            parts.append(cur)
            cur = []
    if cur:
        parts.append(cur)
    return [x for x in parts if len(x) >= 2]


def _long_distance(tags: dict) -> bool:
    if tags.get("service") in ("long_distance", "high_speed", "night"):
        return True
    if tags.get("route") == "train" and re.fullmatch(r"\d{4,}", str(tags.get("ref") or "")):
        return True                       # numbered regional / long-distance trains, not a line
    text = " ".join(str(tags.get(k) or "") for k in ("network", "operator", "brand", "name", "ref"))
    return bool(_LONG_DISTANCE.search(text))


def _query(url: str, query: str, timeout: float) -> list[dict]:
    r = requests.post(url, data={"data": query}, timeout=timeout, headers={"User-Agent": UA})
    r.raise_for_status()
    return r.json().get("elements") or []


def download(ville: dict, types: list[str], timeout: float = 280) -> dict:
    unknown = [t for t in types if t not in MODES]
    if unknown:
        raise ValueError(f"types de transport inconnus : {unknown} ({', '.join(MODES)})")
    routes = sorted({r for t in types for r in MODES[t]})
    s, w, n, e = _bbox(ville)
    bb = f"({s},{w},{n},{e})"
    query = f"[out:json][timeout:{int(timeout) - 30}];"
    if routes:
        query += (f'relation["type"="route"]["route"~"^({"|".join(routes)})$"]{bb}->.r;'
                  '.r out geom;node(r.r);out body;')
    if "velo" in types:
        query += f'node["amenity"="bicycle_rental"]{bb};out body;'
    elements, error = [], None
    for url in OVERPASS:
        try:
            elements = _query(url, query, timeout)
        except (requests.RequestException, ValueError) as exc:
            error = exc
            continue
        if elements:
            break
    if not elements and error:
        raise error
    nodes = {el["id"]: el for el in elements if el.get("type") == "node"}
    mode_of = {route: t for t in types for route in MODES[t]}

    lines: dict[str, dict] = {}
    stops: dict[int, dict] = {}
    drawn: set[str] = set()
    for rel in (el for el in elements if el.get("type") == "relation"):
        tags = rel.get("tags") or {}
        if _long_distance(tags):
            continue
        mode = mode_of.get(tags.get("route"), "")
        ref = str(tags.get("ref") or tags.get("name") or rel["id"]).strip()
        lid = line_id(mode, ref)
        line = lines.setdefault(lid, {"id": lid, "ref": ref, "mode": mode, "nom": tags.get("name") or ref,
                                      "couleur": tags.get("colour") or "", "traces": []})
        # bus: one direction is enough to draw (hundreds of lines); rail: both, they often differ
        draw = mode != "bus" or lid not in drawn
        drawn.add(lid)
        for m in rel.get("members") or []:
            if m.get("type") == "way" and m.get("geometry") and m.get("role", "") in ("", "forward", "backward"):
                if draw and len(line["traces"]) < 400:
                    line["traces"].append([[g["lat"], g["lon"]] for g in m["geometry"]])
            elif m.get("type") == "node":
                node = nodes.get(m["ref"]) or {}
                name = (node.get("tags") or {}).get("name")
                if name and node.get("lat") is not None:
                    st = stops.setdefault(m["ref"], {"nom": name, "lat": node["lat"], "lon": node["lon"],
                                                     "mode": mode, "lignes": set()})
                    st["lignes"].add(lid)
    if "velo" in types:
        networks = set()
        for node in nodes.values():
            t = node.get("tags") or {}
            if t.get("amenity") != "bicycle_rental" or node.get("lat") is None:
                continue
            networks.add(t.get("network") or t.get("operator") or "")
            stops[node["id"]] = {"nom": t.get("name") or f"Station {t.get('ref') or ''}".strip(),
                                 "lat": node["lat"], "lon": node["lon"], "mode": "velo", "lignes": {VELO}}
        if networks:
            label = ", ".join(sorted(x for x in networks if x)[:3]) or "vélos en libre-service"
            lines[VELO] = {"id": VELO, "ref": "Vélo", "mode": "velo", "nom": label, "couleur": "#e11d48", "traces": []}

    # one entry per station: the stop positions and platforms of the same name within 400 m
    stations: list[dict] = []
    by_name: dict[tuple, list[dict]] = {}
    for st in stops.values():
        key = (normalize(st["nom"]), st["mode"])
        same = None if st["mode"] == "velo" else next(
            (x for x in by_name.get(key, []) if km_between(x["lat"], x["lon"], st["lat"], st["lon"]) < 0.4), None)
        if same:
            k = same["_n"]
            same["lat"] = (same["lat"] * k + st["lat"]) / (k + 1)
            same["lon"] = (same["lon"] * k + st["lon"]) / (k + 1)
            same["_n"] = k + 1
            same["lignes"] |= st["lignes"]
        else:
            new = {**st, "_n": 1, "lignes": set(st["lignes"])}
            stations.append(new)
            by_name.setdefault(key, []).append(new)
    order = {t: i for i, t in enumerate(types)}
    m = 2 / 111.0                                     # the area, plus ~2 km
    area = (s - m, w - m * 1.4, n + m, e + m * 1.4)
    out_lines = []
    for i, line in enumerate(sorted(lines.values(), key=lambda l: (order.get(l["mode"], 99), _natural(l["ref"])))):
        line["couleur"] = line["couleur"] or PALETTE[i % len(PALETTE)]
        if not line["couleur"].startswith("#") and re.fullmatch(r"[0-9a-fA-F]{6}", line["couleur"]):
            line["couleur"] = "#" + line["couleur"]
        seen_ways, traces = set(), []
        for t in line["traces"]:              # both directions often run on the same tracks
            sig = (round(t[0][0], 5), round(t[0][1], 5), round(t[-1][0], 5), round(t[-1][1], 5), len(t))
            rev = (sig[2], sig[3], sig[0], sig[1], len(t))
            if len(t) < 2 or sig in seen_ways or rev in seen_ways:
                continue
            seen_ways.add(sig)
            traces += [_thin(part, 60 if line["mode"] == "bus" else 25) for part in _clip(t, area)]
        line["traces"] = traces
        out_lines.append(line)
    used = {l["id"] for l in out_lines}
    return {
        "date": datetime.now().isoformat(timespec="seconds"),
        "types": types,
        "lignes": out_lines,
        "arrets": [{"nom": s["nom"], "lat": round(s["lat"], 6), "lon": round(s["lon"], 6), "mode": s["mode"],
                    "lignes": sorted((x for x in s["lignes"] if x in used), key=lambda x: _natural(line_ref(x)))}
                   for s in stations if s["lignes"] & used],
    }


def _natural(ref: str):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", str(ref))]


def network(cfg: dict, refresh: bool = False, log=print, fetch: bool = True) -> dict | None:
    """The search's transport network (downloaded when missing or older than `jours_cache`;
    `fetch=False`: only what is already saved, for the dashboard and the AI)."""
    tcfg = cfg.get("transports") or {}
    types = list(tcfg.get("types") or [])
    if not types:
        return None
    path = cache_path(cfg)
    key = str(path)
    data = _memo.get(key)
    if data is None and path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            data = None
    stale = (data is None or data.get("types") != types or refresh
             or "id" not in ((data.get("lignes") or [{}])[0])          # saved before lines had ids
             or datetime.fromisoformat(data["date"]) < datetime.now() - timedelta(days=int(tcfg.get("jours_cache") or 30)))
    if stale and not fetch:
        return data if data and "id" in ((data.get("lignes") or [{}])[0]) else None
    if stale:
        try:
            log(f"  Transports : téléchargement des lignes ({', '.join(types)}) depuis OpenStreetMap…")
            fresh = download(cfg["ville"], types)
            if fresh["arrets"]:
                data = fresh
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                n = {t: sum(l["mode"] == t for l in data["lignes"]) for t in types if t != "velo"}
                velo = sum(s["mode"] == "velo" for s in data["arrets"])
                log("  Transports : " + ", ".join(f"{v} lignes de {LABELS[t]}" for t, v in n.items() if v)
                    + (f", {velo} stations de vélos" if velo else ""))
        except (requests.RequestException, ValueError, KeyError) as exc:
            log(f"  Transports : OpenStreetMap ne répond pas ({exc.__class__.__name__}), "
                + ("ancien réseau gardé" if data else "pas de réseau"))
    if data and "id" not in ((data.get("lignes") or [{}])[0]):
        data = None
    if data:
        _memo[key] = data
    return data


def line_traces(net: dict | None, lid: str) -> list:
    """One line's traces (the dashboard loads bus lines one by one, when picked)."""
    return next((l["traces"] for l in (net or {}).get("lignes") or [] if l["id"] == lid), [])


def nearest(net: dict, lat: float, lon: float, modes: list[str] | None = None) -> tuple[dict | None, float]:
    best, best_km = None, 1e9
    for st in net.get("arrets") or []:
        if modes and st["mode"] not in modes:
            continue
        if abs(st["lat"] - lat) > 0.05 or abs(st["lon"] - lon) > 0.07:   # cheap pre-filter (~5 km)
            continue
        km = km_between(lat, lon, st["lat"], st["lon"])
        if km < best_km:
            best, best_km = st, km
    return best, best_km


def near(d: dict, net: dict | None, ville: dict | None, modes: list[str] | None = None) -> dict | None:
    """The listing's nearest stop (of `modes`): {arret, lignes, mode, metres, minutes, precision}."""
    if not net:
        return None
    lat, lon, precision = position(d, ville)
    if lat is None:
        return None
    st, km = nearest(net, lat, lon, modes)
    if not st:
        return None
    return {"arret": st["nom"], "lignes": st["lignes"], "mode": st["mode"], "metres": int(round(km * 1300)),
            "minutes": max(1, round(km * WALK_MIN_PER_KM)), "precision": precision}


def by_line(d: dict, net: dict | None, ville: dict | None) -> dict[str, dict]:
    """For each line within ~2 km, the listing's nearest stop on it:
    {"tram:4A": {arret, minutes, metres}} (the dashboard filters and sorts by the lines picked)."""
    if not net:
        return {}
    lat, lon, _ = position(d, ville)
    if lat is None:
        return {}
    best: dict[str, tuple[float, dict]] = {}
    dlat, dlon = LINE_KM_MAX / 111, LINE_KM_MAX / (111 * math.cos(math.radians(lat)))
    for st in net.get("arrets") or []:
        if abs(st["lat"] - lat) > dlat or abs(st["lon"] - lon) > dlon:
            continue
        km = km_between(lat, lon, st["lat"], st["lon"])
        if km > LINE_KM_MAX or (st["mode"] == "bus" and km > BUS_KM_MAX):
            continue
        for lid in st["lignes"]:
            if lid not in best or km < best[lid][0]:
                best[lid] = (km, st)
    return {lid: {"arret": st["nom"], "metres": int(round(km * 1300)), "minutes": max(1, round(km * WALK_MIN_PER_KM))}
            for lid, (km, st) in best.items()}


def describe(t: dict | None) -> str:
    """One line for the AI prompt."""
    if not t:
        return ""
    refs = [line_ref(x) for x in t["lignes"]]
    approx = " (position approximative)" if t.get("precision") in ("quartier", "district") else ""
    if t["mode"] == "velo":
        return f"Station de vélos en libre-service la plus proche : {t['arret']}, environ {t['minutes']} min à pied{approx}"
    return (f"Arrêt de {LABELS.get(t['mode'], t['mode'])} le plus proche : {t['arret']} "
            f"(ligne{'s' if len(refs) > 1 else ''} {', '.join(refs)}), environ {t['minutes']} min à pied{approx}")
