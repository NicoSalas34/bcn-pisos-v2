"""Events for the phone app: new interesting listings, price drops, finished searches.

The server keeps the last events in `data/evenements.json`; the Android app reads them live
from GET /api/flux (server-sent events) and asks again with ?depuis=<last id> after a
disconnection, so none is lost while the phone was offline.

What is worth a notification (config `notifications`):
  note_min: 60         new listing: only when the AI scored it at least this (0 = all)
  baisses_prix: true   a listing seen before is now cheaper
  fin_recherche: true  one summary per finished search

Each city can also have its own filters, chosen in the page ("Notifications" panel, stored in
the base, meta `filtres_notif`): the same as the page's filters (rent, size, type, furnished,
travel, stop, districts, sites, AI score...). Only listings that pass them are announced.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

KEEP = 300
DEFAULTS = {"actif": True, "note_min": 60, "baisses_prix": True, "fin_recherche": True,
            "attente_ia_jours": 2}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("notifications") or {})}


class EventLog:
    """Numbered events, kept on disk; `wait` blocks until there is one newer than an id."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.cond = threading.Condition()
        try:
            self.events = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.events = []

    @property
    def last_id(self) -> int:
        return self.events[-1]["id"] if self.events else 0

    def add(self, kind: str, **fields) -> dict:
        with self.cond:
            ev = {"id": self.last_id + 1, "date": datetime.now().isoformat(timespec="seconds"),
                  "type": kind, **fields}
            self.events = (self.events + [ev])[-KEEP:]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.events, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            self.cond.notify_all()
        return ev

    def since(self, after: int) -> list[dict]:
        """Events newer than `after`; a negative id means "from now on" (nothing yet)."""
        if after < 0:
            return []
        return [e for e in self.events if e["id"] > after]

    def wait(self, after: int, timeout: float) -> list[dict]:
        with self.cond:
            self.cond.wait_for(lambda: self.last_id > after, timeout=timeout)
            return self.since(after)


# ------------------------------------------------------------------ filters chosen in the page
def trip_minutes(g: dict, mode: str = "tc"):
    it = (g.get("itineraire") or {}).get("velo" if mode == "velo" else "tc")
    if it and it.get("minutes") is not None:
        return it["minutes"]
    return None if mode == "velo" else g.get("trajet_min")


def walk_of(g: dict, lines: list[str]):
    """The nearest stop (of the chosen lines, if any): {minutes, metres...} or None."""
    if not lines:
        return g.get("transport")
    best = None
    for lid in lines:
        s = (g.get("par_ligne") or {}).get(lid)
        if s and (best is None or s.get("metres", 1e9) < best.get("metres", 1e9)):
            best = s
    return best


def matches(g: dict, f: dict | None) -> bool:
    """Does a listing (dashboard.prepare + finish) pass the filters saved from the page?
    Same rules as the page's own filters (dashboard.html, filtered())."""
    if not f:
        return True
    num = lambda k: float(f[k]) if f.get(k) not in (None, "", 0, "0") else None
    price, size, rooms = g.get("price"), g.get("size"), g.get("rooms")
    sites = f.get("sites") or []
    if sites and not ({g.get("source")} | {a.get("source") for a in g.get("also") or []}) & set(sites):
        return False
    if num("prix_min") is not None and price is not None and price < num("prix_min"):
        return False
    if num("prix_max") is not None and price is not None and price > num("prix_max"):
        return False
    t = f.get("type") or "all"
    if t != "all" and rooms is not None:
        n = int(str(t).lstrip("r") or 0)
        if (f.get("plus", True) or n >= int(f.get("type_max") or 99)) and rooms < n:
            return False
        if not (f.get("plus", True) or n >= int(f.get("type_max") or 99)) and rooms != n:
            return False
    m = f.get("meuble") or "all"
    if m != "all" and g.get("meuble") != m and not (f.get("meuble_inconnu", True) and not g.get("meuble")):
        return False
    lines = f.get("lignes") or []
    w = walk_of(g, lines)
    if lines and not w:
        return False
    if num("marche_max") is not None and w and w.get("minutes") is not None and w["minutes"] > num("marche_max"):
        return False
    tm = trip_minutes(g, f.get("trajet_mode") or "tc")
    if num("trajet_max") is not None and tm is not None and tm > num("trajet_max"):
        return False
    if num("surface_min") is not None and size is not None and size < num("surface_min"):
        return False
    if f.get("quartiers") and g.get("district") not in f["quartiers"]:
        return False
    v = g.get("ia") or {}
    if num("score_min") is not None and not (v.get("score") is not None and v["score"] >= num("score_min")):
        return False
    if f.get("sans_alerte") and v.get("alertes"):
        return False
    if f.get("sans_court_terme") and g.get("court_terme"):
        return False
    feats = set(g.get("features") or [])
    if any(x not in feats for x in f.get("equipements") or []):
        return False
    return True


def describe(f: dict | None, s: dict) -> str:
    """The filters in a few words, for the page."""
    if not f:
        return (f"toutes les nouvelles annonces notées au moins {s['note_min']}/100 par l'IA"
                if s.get("note_min") else "toutes les nouvelles annonces")
    bits = []
    if f.get("type") not in (None, "all"):
        n = int(str(f["type"]).lstrip("r") or 0)
        bits.append(("studio" if n == 0 else f"T{n + 1}") + (" et +" if f.get("plus", True) else ""))
    if f.get("prix_min") or f.get("prix_max"):
        bits.append(f"{f.get('prix_min') or 0}–{f.get('prix_max') or '…'} €")
    if f.get("meuble") not in (None, "all"):
        bits.append(f["meuble"])
    if f.get("surface_min"):
        bits.append(f"≥ {f['surface_min']} m²")
    if f.get("trajet_max"):
        bits.append(f"trajet ≤ {f['trajet_max']} min" + (" à vélo" if f.get("trajet_mode") == "velo" else ""))
    if f.get("marche_max"):
        bits.append(f"arrêt ≤ {f['marche_max']} min à pied")
    if f.get("lignes"):
        bits.append(f"{len(f['lignes'])} ligne(s)")
    if f.get("quartiers"):
        bits.append(", ".join(f["quartiers"][:3]) + ("…" if len(f["quartiers"]) > 3 else ""))
    if f.get("score_min"):
        bits.append(f"IA ≥ {f['score_min']}")
    if f.get("sans_court_terme"):
        bits.append("sans court terme")
    if f.get("sans_alerte"):
        bits.append("sans alerte IA")
    if f.get("equipements"):
        bits.append(", ".join(f["equipements"]))
    return " · ".join(bits) or "toutes les nouvelles annonces"


# ------------------------------------------------------------------ what changed
def _money(p) -> str:
    return f"{p:,.0f} €".replace(",", " ") if p else "prix ?"


def _short(g: dict, ville: str) -> str:
    bits = [_money(g.get("price"))]
    if g.get("size"):
        bits.append(f"{g['size']:.0f} m²")
    if g.get("district"):
        bits.append(str(g["district"]))
    return f"{ville} · " + " · ".join(bits)


def _trip(g: dict) -> str:
    it = (g.get("itineraire") or {})
    tc, velo = it.get("tc"), it.get("velo")
    parts = []
    if tc:
        parts.append(f"{tc['minutes']} min en transports ({tc['trajet']})" if tc.get("trajet")
                     else f"{tc['minutes']} min en transports")
    if velo:
        parts.append(f"{velo['minutes']} min à vélo")
    t = g.get("transport")
    if not parts and t:
        from .transports import LABELS, line_ref
        refs = ", ".join(line_ref(x) for x in t.get("lignes") or [])
        parts.append(f"{t['minutes']} min à pied de {t['arret']} ({LABELS.get(t['mode'], t['mode'])} {refs})")
    return " · ".join(p for p in parts if p)


def _urls(g: dict) -> set[str]:
    return {u for u in [g.get("url")] + [a.get("url") for a in g.get("also") or []] if u}


def collect(cfg: dict, log: EventLog, error: str = "", started: str = "", out=print,
            resume: bool = True) -> list[dict]:
    """Compares the stored listings with what was already announced, and adds the events.
    The first time, it only remembers what exists (no flood of old listings)."""
    from .config import resolve
    from .dashboard import prepare
    from .itineraires import lookup
    from .store import Store

    s = settings(cfg)
    if not s["actif"]:
        return []
    pid = cfg.get("_id") or "barcelone"
    ville = (cfg.get("ville") or {}).get("nom") or pid
    store = Store(resolve(cfg, cfg["sortie"]["base"]))
    ia_on = bool((cfg.get("ia") or {}).get("actif"))
    verdicts = store.ia_all()
    from .transports import network
    reseau = network(cfg, log=lambda *a: None, fetch=False) if cfg.get("transports", {}).get("types") else None
    groups = prepare(store.active_listings(), store.last_run(), cfg.get("trajet"), cfg.get("ville"),
                     reseau, cfg.get("transports"), lookup(cfg))
    from .dashboard import finish
    for g in groups:
        finish(g, verdicts.get(g["uid"]))
    filt = store.get_meta("filtres_notif")        # chosen in the page; None: config's note_min
    if filt and not filt.get("actif", True):
        filt, mute = None, True
    else:
        mute = False
    baisses = filt.get("baisses_prix", s["baisses_prix"]) if filt else s["baisses_prix"]
    memo = store.get_meta("notifications")
    first_time = memo is None
    memo = memo or {"vues": [], "prix": {}}
    seen, prices = set(memo["vues"]), dict(memo["prix"])
    old = (datetime.now() - timedelta(days=float(s["attente_ia_jours"]))).isoformat(timespec="seconds")
    page = f"/{pid}/"
    events, new, good, drops = [], 0, 0, 0
    for g in groups:
        urls = _urls(g)
        key = g.get("url") or g["uid"]
        price = g.get("price")
        if not first_time and urls and not (urls & seen):
            v = verdicts.get(g["uid"]) or {}
            score = v.get("score")
            if score is None and ia_on and g["first_seen"] > old:
                continue                    # not scored yet: decided at a later run
            new += 1
            seen |= urls
            wanted = matches(g, filt) if filt else (score is None or score >= int(s["note_min"] or 0))
            if wanted and not mute:
                good += 1
                text = " — ".join(x for x in [_trip(g), (v.get("resume") or g.get("title") or "")[:300]] if x)
                events.append(dict(kind="annonce", recherche=pid, ville=ville,
                                   titre=("Nouvelle annonce" + (f" · IA {score}/100" if score is not None else "")),
                                   sous_titre=_short(g, ville), texte=text, url=g.get("url"),
                                   image=g.get("image"), page=page, score=score))
        else:
            seen |= urls
        before = prices.get(key)
        if price and before and price < before and not first_time and baisses and not mute and matches(g, filt):
            drops += 1
            v = verdicts.get(g["uid"]) or {}
            events.append(dict(kind="prix", recherche=pid, ville=ville,
                               titre=f"Baisse de prix : {_money(before)} → {_money(price)}",
                               sous_titre=_short(g, ville),
                               texte=" — ".join(x for x in [_trip(g), g.get("title") or ""] if x),
                               url=g.get("url"), image=g.get("image"), page=page, score=v.get("score")))
        if price:
            prices[key] = price
    active_keys = {g.get("url") or g["uid"] for g in groups}
    prices = {k: v for k, v in prices.items() if k in active_keys}
    store.set_meta("notifications", {"vues": sorted(seen)[-5000:], "prix": prices})
    if s["fin_recherche"] and resume:      # not after a veille
        if error:
            summary = f"La recherche a échoué : {error[:200]}"
        elif first_time:
            summary = f"{len(groups)} annonces en ligne. Les notifications commencent à la prochaine recherche."
        else:
            summary = (f"{new} nouvelle{'s' if new > 1 else ''} annonce{'s' if new > 1 else ''}"
                       + (f", dont {good} intéressante{'s' if good > 1 else ''}" if new else "")
                       + (f" · {drops} baisse{'s' if drops > 1 else ''} de prix" if drops else "")
                       + f" · {len(groups)} en ligne")
        events.append(dict(kind="recherche", recherche=pid, ville=ville, titre=f"{ville} : recherche terminée",
                           texte=summary, page=page, nouvelles=new, interessantes=good, baisses=drops,
                           erreur=error or ""))
    added = [log.add(e.pop("kind"), **e) for e in events]
    if added:
        out(f"  Notifications : {len(added)} événement(s) pour l'application.")
    return added
