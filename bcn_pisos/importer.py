"""Stores listings that arrive from the user's browser (Chrome import, bookmarklet), outside a
search run: same criteria, positions and withdrawal rules as the sites read by the program."""
from __future__ import annotations

from datetime import datetime, timedelta

from .config import resolve
from .models import Listing


def cutoff(cfg: dict, name: str, started: str, default: float = 7) -> str:
    """A listing is only withdrawn once it has not been seen for `jours_avant_retrait` days:
    only the first results pages are read, so missing one run means little (and the listings
    missing from them are checked on their own page meanwhile, see verification.py)."""
    days = float((cfg["sources"].get(name) or {}).get("jours_avant_retrait") or default)
    return min(started, (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds"))


def import_listings(cfg: dict, name: str, found: list[Listing],
                    details: dict[str, tuple[str, list[str]]] | None = None) -> dict:
    """`details`: {source_id: (full description, facts)} read on the listings' own pages."""
    from .filters import apply_criteria, dedupe_within_source, too_far
    from .geo import fill_missing_positions
    from .store import Store, now

    found = dedupe_within_source(found)
    kept, dropped = apply_criteria(found, cfg["recherche"])
    far = [l for l in kept if too_far(l, cfg.get("trajet"))]
    if far:
        kept = [l for l in kept if l not in far]
        dropped["trop loin"] += len(far)
    fill_missing_positions(kept, resolve(cfg, "data/geocache.json"), cfg.get("ville"))
    store = Store(resolve(cfg, cfg["sortie"]["base"]))
    started = now()
    stats = store.upsert(kept, started)
    gone = store.deactivate_missing(name, cutoff(cfg, name, started)) if found else 0
    n = 0
    for sid, (texte, fiche) in (details or {}).items():
        store.save_details(f"{name}:{sid}", (texte or "")[:8000], (fiche or [])[:40])
        n += bool(texte)
    return {"trouvees": len(found), "gardees": len(kept), **stats, "retirees": gone, "fiches": n,
            "sans_position": sum(l.lat is None for l in kept), "ecartees": dict(dropped.most_common())}
