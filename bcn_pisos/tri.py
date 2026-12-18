"""Sorting of the stored listings: withdraws the ones that are probably gone.

Two cases, depending on whether the program can still look at the listing's site:

- sites read at each run (DIRECTES, plus Idealista with API keys): already handled by the search
  itself (run_search): a listing missing from the results pages has its own page opened to see
  whether it is still online (verification.py), and is withdrawn when the page is gone or after
  `jours_avant_retrait` days without being seen;
- the other sites (their listings come from the alert e-mails, or from older readings in the
  user's Chrome): their pages refuse programs, so nothing can be checked. A listing is withdrawn
  `jours_sans_nouvelles` days after it was last seen (in an e-mail or a reading), and in any case
  once it went online more than `age_max_jours` days ago (a flat that cheap does not stay free
  for a month; the e-mails do not say when it is let).

config.yaml, section `tri` (shared or per search):
  age_max_jours: 30             0 = no age limit
  jours_sans_nouvelles: 10
  age_max_tous_sites: false     true = the age limit also applies to the sites read at each run
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

from .config import resolve

DEFAUTS = {"age_max_jours": 30, "jours_sans_nouvelles": 10, "age_max_tous_sites": False}


def sites_verifiables() -> set[str]:
    """The sites the cloud collector reads at each run (their listings are checked by the search)."""
    from .sources import DIRECTES
    from .sources.idealista import has_api_keys
    return set(DIRECTES) | ({"idealista"} if has_api_keys() else set())


def mise_en_ligne(data: dict, first_seen: str) -> str:
    """When the listing went online: the site's publication date when it gives one (and it is not
    later than when the program first saw it, which would be a refresh date), else first seen."""
    pub = str(data.get("published") or "")[:19]
    if len(pub) >= 10 and pub[:4].isdigit() and pub <= first_seen:
        return pub
    return first_seen


def trier(p: dict, verifiables: set[str] | None = None) -> dict:
    """Withdraws the probably-gone listings of one search. Returns the counts."""
    from .store import Store, now

    reg = {**DEFAUTS, **(p.get("tri") or {})}
    verifiables = sites_verifiables() if verifiables is None else verifiables
    store = Store(resolve(p, p["sortie"]["base"]))
    maintenant = datetime.now()
    sans_nouvelles = (maintenant - timedelta(days=float(reg["jours_sans_nouvelles"] or 0))).isoformat(timespec="seconds")
    age_max = float(reg["age_max_jours"] or 0)
    trop_vieux = (maintenant - timedelta(days=age_max)).isoformat(timespec="seconds") if age_max else ""
    a_retirer: dict[str, str] = {}
    for r in store.db.execute("SELECT uid, source, data, first_seen, last_seen FROM listings WHERE active=1"):
        verifiable = r["source"] in verifiables
        if not verifiable and reg["jours_sans_nouvelles"] and r["last_seen"] < sans_nouvelles:
            a_retirer[r["uid"]] = "sans nouvelles"
        elif trop_vieux and (not verifiable or reg["age_max_tous_sites"]) \
                and mise_en_ligne(json.loads(r["data"]), r["first_seen"]) < trop_vieux:
            a_retirer[r["uid"]] = "trop ancienne"
    for uid in a_retirer:
        store.db.execute("UPDATE listings SET active=0, checked=? WHERE uid=? AND active=1", (now(), uid))
    store.db.commit()
    res = {"sans_nouvelles": sum(v == "sans nouvelles" for v in a_retirer.values()),
           "trop_anciennes": sum(v == "trop ancienne" for v in a_retirer.values()),
           "actives": store.db.execute("SELECT COUNT(*) FROM listings WHERE active=1").fetchone()[0]}
    store.set_meta("tri", {**res, "date": now()})
    return res


def trier_tout(recherches: list[dict]) -> None:
    if not os.environ.get("BCN_CI"):
        # on a computer, the Chrome readings refresh the other sites: only the age limit is safe
        # to apply there, and the server does its own checks; the sorting is the cloud's job
        print("tri : réservé à la collecte cloud (BCN_CI=1)")
        return
    verifiables = sites_verifiables()
    for p in recherches:
        r = trier(p, verifiables)
        print(f"  {p['ville']['nom']} : {r['trop_anciennes']} retirées car en ligne depuis plus de "
              f"{(p.get('tri') or {}).get('age_max_jours', DEFAUTS['age_max_jours'])} jours,"
              f" {r['sans_nouvelles']} sans nouvelles depuis "
              f"{(p.get('tri') or {}).get('jours_sans_nouvelles', DEFAUTS['jours_sans_nouvelles'])} jours,"
              f" {r['actives']} restent actives")
