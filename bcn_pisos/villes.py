"""What the program knows about each city: centre, area, neighbourhoods (with keywords to
recognise them in listings) and the name used to geocode addresses.

A search (config `recherches.<id>`) whose id is listed here gets these values by default; any
other city needs at least `ville: {nom, pays, centre}` in config.yaml.
"""
from __future__ import annotations

import re

from .parsing import _BARRIS, normalize

CITIES = {
    "barcelone": {
        "nom": "Barcelone", "pays": "es", "geocodage": "Barcelona",
        "centre": [41.3874, 2.1686], "rayon_km": 12,
        "quartiers": {
            "Ciutat Vella": [41.3815, 2.1765], "Eixample": [41.3925, 2.1630],
            "Sants-Montjuïc": [41.3735, 2.1420], "Les Corts": [41.3855, 2.1305],
            "Sarrià-Sant Gervasi": [41.4030, 2.1310], "Gràcia": [41.4045, 2.1555],
            "Horta-Guinardó": [41.4200, 2.1630], "Nou Barris": [41.4395, 2.1770],
            "Sant Andreu": [41.4340, 2.1900], "Sant Martí": [41.4080, 2.2000],
        },
        "mots_quartiers": _BARRIS,
    },
    "montpellier": {
        "nom": "Montpellier", "pays": "fr", "geocodage": "Montpellier",
        "centre": [43.6108, 3.8767], "rayon_km": 10,
        "code_postal": "34000", "code_insee": "34172",
        # the city's seven official quartiers (approximate centres)
        "quartiers": {
            "Montpellier-Centre": [43.6108, 3.8767], "Croix-d'Argent": [43.5930, 3.8590],
            "Les Cévennes": [43.6180, 3.8440], "Mosson": [43.6230, 3.8200],
            "Hôpitaux-Facultés": [43.6340, 3.8600], "Port-Marianne": [43.6000, 3.9000],
            "Prés d'Arènes": [43.5900, 3.8800],
        },
        # sous-quartiers, accent-free, most specific first
        "mots_quartiers": [
            ("Port-Marianne", ["port marianne", "port-marianne", "jacques coeur", "consuls de mer",
                               "richter", "millenaire", "odysseum", "grisettes", "pablo picasso",
                               "pompignane", "rive gauche", "parc marianne"]),
            ("Hôpitaux-Facultés", ["hopitaux", "facultes", "euromedecine", "malbosc", "aiguelongue",
                                   "plan des 4 seigneurs", "plan des quatre seigneurs", "vert bois",
                                   "saint priest", "st priest", "hauts de boutonnet", "zolad",
                                   "universites", "agropolis", "lavalette"]),
            ("Mosson", ["mosson", "paillade", "celleneuve", "grand mail", "hauts de massane",
                        "les hauts de saint priest"]),
            ("Les Cévennes", ["cevennes", "alco", "petit bard", "pergola", "saint clement",
                              "clementville", "chamberte", "martelle", "las rebes", "tonnelles"]),
            ("Croix-d'Argent", ["croix d'argent", "croix d argent", "estanove", "lepic", "mas drevon",
                                "pas du loup", "tastavin", "bagatelle", "ovalie", "lemasson",
                                "val de croze", "mas de bagnol"]),
            ("Prés d'Arènes", ["pres d'arenes", "pres d arenes", "aiguerelles", "cite mion",
                               "la rauze", "saint martin", "tournezy", "garosud", "sabines"]),
            ("Montpellier-Centre", ["ecusson", "centre historique", "comedie", "antigone", "gares",
                                    "gare saint roch", "saint roch", "boutonnet", "beaux arts",
                                    "les aubes", "aubes", "arceaux", "figuerolles", "gambetta",
                                    "saint lazare", "saint denis",
                                    "observatoire", "centre ville", "centre-ville", "peyrou",
                                    "saint charles"]),
        ],
    },
}


def city_of(pid: str, override: dict | None) -> dict:
    """The `ville` of a search: the known city's values, overridden by config.yaml."""
    base = dict(CITIES.get(pid, {}))
    base.update({k: v for k, v in (override or {}).items() if v is not None})
    base.setdefault("nom", pid.capitalize())
    base.setdefault("geocodage", base["nom"])
    base.setdefault("rayon_km", 12)
    base.setdefault("quartiers", {})
    base.setdefault("mots_quartiers", [])
    return base


def district_for(ville: dict, *texts: str | None) -> str:
    """The neighbourhood a listing's texts point to, among the city's `quartiers` ('' if none)."""
    def norm(t):
        return normalize(t).replace("-", " ")
    blob = " " + norm(" ".join(t for t in texts if t)) + " "
    if not blob.strip():
        return ""
    for name in ville.get("quartiers") or {}:          # the quartier's own name first
        if re.search(rf"(?<![a-z]){re.escape(norm(name))}(?![a-z])", blob):
            return name
    for district, keywords in ville.get("mots_quartiers") or []:
        for kw in keywords:
            if re.search(rf"(?<![a-z]){re.escape(norm(kw))}(?![a-z])", blob):
                return district
    return ""
