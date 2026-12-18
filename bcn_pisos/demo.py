"""Fictitious listings to try the dashboard without any network access.

Every listing is marked as a demo: titles start with [DÉMO] and links point to
example.com, so they can never be mistaken for real offers.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from pathlib import Path

from .models import Listing
from .store import Store

_PLACES = [
    ("Gràcia", "Vila de Gràcia", 41.4036, 2.1567), ("Eixample", "Sant Antoni", 41.3790, 2.1620),
    ("Eixample", "Dreta de l'Eixample", 41.3950, 2.1700), ("Sant Martí", "Poblenou", 41.4030, 2.2000),
    ("Sants-Montjuïc", "Poble-sec", 41.3730, 2.1600), ("Ciutat Vella", "El Born", 41.3850, 2.1820),
    ("Les Corts", "Les Corts", 41.3860, 2.1300), ("Sarrià-Sant Gervasi", "Sant Gervasi-Galvany", 41.3980, 2.1440),
    ("Horta-Guinardó", "El Guinardó", 41.4170, 2.1700), ("Sant Andreu", "La Sagrera", 41.4220, 2.1890),
]
_FEATS = ["ascenseur", "terrasse", "balcon", "meublé", "climatisation", "chauffage", "extérieur", "parking"]


def make_demo(db_path: str | Path, n: int = 60, seed: int = 7) -> None:
    rnd = random.Random(seed)
    db_path = Path(db_path)
    if db_path.exists():
        db_path.unlink()
    store = Store(db_path)
    sources = ["idealista", "fotocasa", "habitaclia", "pisos"]

    # an "older" run, then the latest run: gives new listings and price changes
    old_run = (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds")
    rid, _ = store.start_run()
    listings = []
    for i in range(n):
        district, barri, lat, lon = rnd.choice(_PLACES)
        rooms = rnd.choice([1, 2, 2, 2, 3, 3, 4])
        size = rnd.randint(40 + rooms * 10, 60 + rooms * 22)
        price = round(size * rnd.uniform(14, 24) / 10) * 10
        src = rnd.choice(sources)
        listings.append(Listing(
            source=src, source_id=f"demo{i:03d}", url=f"https://example.com/demo/{i}",
            title=f"[DÉMO] Piso de {rooms} habitaciones en {barri}",
            price=price, size=size, rooms=rooms, bathrooms=1 if rooms < 3 else 2,
            floor=str(rnd.randint(1, 7)), address=f"{barri}, Barcelona", neighborhood=barri,
            district=district,
            lat=lat + rnd.uniform(-.006, .006) if i % 5 else None,
            lon=lon + rnd.uniform(-.008, .008) if i % 5 else None,
            features=rnd.sample(_FEATS, rnd.randint(1, 4)),
            description="Annonce fictive générée pour la démonstration.",
        ))
    store.upsert(listings[:40], old_run)
    store.db.execute("UPDATE runs SET started=? WHERE id=?", (old_run, rid))
    store.finish_run(rid, {"sources": {}})

    rid, started = store.start_run()
    for l in listings[:40:6]:            # a few price changes
        l.price = l.price - rnd.choice([50, 75, 100]) if rnd.random() < .8 else l.price + 50
    store.upsert(listings, started)
    report = {"sources": {s: {"statut": "ok", "gardees": sum(1 for l in listings if l.source == s)}
                          for s in sources}}
    store.finish_run(rid, report)
