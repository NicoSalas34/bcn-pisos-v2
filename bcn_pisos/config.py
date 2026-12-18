"""Loading of config.yaml with defaults.

config.yaml holds shared settings plus one entry per search under `recherches` (a city, its
criteria, its sites...). `profiles()` gives each search its full configuration: the defaults,
overridden by the shared settings, overridden by the search's own. A config.yaml without
`recherches` is a single search, "barcelone".
"""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

DEFAULTS = {
    "recherche": {
        "prix_min": 0,
        "prix_max": None,
        "prix_ideal": None,
        "chambres_min": 0,
        "chambres_max": None,
        "surface_min": 0,
        "districts": [],
        "garder_district_inconnu": True,
        "exclure_location_temporaire": True,
        "exiger_photo": True,
        "mots_exclus": [],
    },
    "sources": {
        "idealista": {"actif": True, "max_pages": 1, "intervalle_api_heures": 8, "centre": "41.3874,2.1686", "distance": 7000,
                      "dossier_pages": "data/idealista", "jours_avant_retrait": 7,
                      "via_chrome": False, "pages_chrome": 3, "modele_chrome": "haiku",
                      "fiches_chrome": 12, "lancer_chrome": True, "attente_chrome": 8,
                      "chrome_binaire": None},
        "fotocasa": {"actif": True, "max_pages": 3},
        "habitaclia": {"actif": True, "max_pages": 3},
        "pisos": {"actif": True, "max_pages": 3, "fiches_max": 25},
        "bienici": {"actif": True, "max_pages": 5},
        "locservice": {"actif": True, "max_pages": 3},
        "wallapop": {"actif": True, "max_pages": 5},          # 40 objets par page (tous types, triés ensuite)
        "enalquiler": {"actif": True, "max_pages": 3},        # 15 annonces par page
        "paruvendu": {"actif": True, "max_pages": 3},         # 30 annonces par page
        "entreparticuliers": {"actif": True, "max_pages": 3}, # 14 annonces par page
        "foncia": {"actif": True, "max_pages": 3},
        "leboncoin": {"actif": True, "via_chrome": True, "pages_chrome": 3},
        "seloger": {"actif": True, "via_chrome": True, "pages_chrome": 3},
        "milanuncios": {"actif": True, "via_chrome": True, "pages_chrome": 4},
        "yaencontre": {"actif": True, "via_chrome": True, "pages_chrome": 3, "fiches_chrome": 10},
        "pap": {"actif": True, "via_chrome": True, "pages_chrome": 3, "fiches_chrome": 10},
        "figaro": {"actif": True, "via_chrome": True, "pages_chrome": 8, "fiches_chrome": 10},
        "ouestfrance": {"actif": True, "via_chrome": True, "pages_chrome": 3, "fiches_chrome": 10},
        "orpi": {"actif": True, "max_pages": 3, "fiches_max": 15},
        "laforet": {"actif": True, "max_pages": 3, "fiches_max": 15},
        "century21": {"actif": True, "max_pages": 3, "fiches_max": 15},
        "citya": {"actif": True, "max_pages": 2, "fiches_max": 15},
        "guyhoquet": {"actif": True, "max_pages": 2, "fiches_max": 10},
        "era": {"actif": True, "max_pages": 2, "fiches_max": 5},
        "lamy": {"actif": True, "max_pages": 2, "fiches_max": 10},
        "courreau": {"actif": True, "max_pages": 3, "fiches_max": 10},
    },
    # withdrawal of the listings that are probably let (tri.py)
    "tri": {"age_max_jours": 30, "jours_sans_nouvelles": 10, "age_max_tous_sites": False},
    # public transport near each listing (OpenStreetMap): tram, metro, train, bus
    "transports": {"types": [], "marche_max_min": 10, "exiger": False, "jours_cache": 30},
    "ville": {},
    # pages read through the user's Chrome (Idealista, Leboncoin, SeLoger)
    "chrome": {"extension": True, "sans_fenetre": True, "modele": "haiku", "lancer": True, "attente": 8,
               "pause_captcha_minutes": 360,
               "captcha_premier_plan": False},
    "ia": {"actif": True, "moteur": "auto", "modele": "claude-opus-5-5", "modele_claude_code": "opus",
           "annonces_par_lot": 12, "lots_en_parallele": 3, "preferences": ""},
    # travel time to one place (work...): None = not computed
    "trajet": None,
    # real travel times to `trajet` (Transitous journey planner), see itineraires.py
    "itineraires": {"actif": True, "max_par_recherche": 200, "jours_cache": 30},
    "reseau": {"delai_min": 3, "delai_max": 7, "timeout": 25},
    "sortie": {
        "base": "data/annonces.sqlite",
        "tableau": "tableau_de_bord.html",
        "ouvrir_navigateur": True,
    },
    "serveur": {"hote": "0.0.0.0", "port": 8000, "recherche_auto_heures": 6, "verification_complete_heures": 24,
                "veille_lente_minutes": 30},
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str | Path) -> dict:
    path = Path(path)
    data = {}
    chiffre = path.with_name(path.name + ".chiffre")
    if path.exists():
        with path.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    elif chiffre.exists():                    # public repository: only the encrypted copy is committed
        from . import coffre
        data = yaml.safe_load(coffre.dechiffrer(chiffre.read_bytes(), coffre.cle(path.resolve().parent))) or {}
    cfg = _merge(DEFAULTS, data)
    cfg["_dir"] = str(path.resolve().parent)
    if not cfg.get("recherches"):             # old single-search config: it is Barcelona's
        cfg.setdefault("_id", "barcelone")
    return cfg


def profiles(cfg: dict) -> dict[str, dict]:
    """Full configuration of each search, by id (order of config.yaml)."""
    from .villes import city_of
    searches = cfg.get("recherches") or {cfg.get("_id") or "barcelone": {}}
    shared = {k: v for k, v in cfg.items() if k != "recherches"}
    out = {}
    for pid, own in searches.items():
        own = own or {}
        if own.get("actif") is False:
            continue
        p = _merge(shared, {k: v for k, v in own.items() if k != "actif"})
        p["_id"] = pid
        p["ville"] = city_of(pid, own.get("ville"))
        if not p["ville"].get("centre") or not p["ville"].get("pays"):
            raise ValueError(f"recherche « {pid} » : indiquez ville.pays et ville.centre dans config.yaml")
        if cfg.get("recherches"):              # each search keeps its own files
            sortie = own.get("sortie") or {}
            p["sortie"]["base"] = sortie.get("base") or f"data/{pid}/annonces.sqlite"
            p["sortie"]["tableau"] = sortie.get("tableau") or f"tableau_{pid}.html"
        out[pid] = p
    return out


def profile(cfg: dict, pid: str | None = None) -> dict:
    """One search's configuration (the first one when `pid` is None)."""
    all_ = profiles(cfg)
    if pid is None:
        return next(iter(all_.values()))
    if pid not in all_:
        raise KeyError(f"recherche inconnue : {pid} (connues : {', '.join(all_)})")
    return all_[pid]


def resolve(cfg: dict, relative: str) -> Path:
    """Resolve a path from the config relative to the config file's folder."""
    p = Path(relative)
    return p if p.is_absolute() else Path(cfg["_dir"]) / p
