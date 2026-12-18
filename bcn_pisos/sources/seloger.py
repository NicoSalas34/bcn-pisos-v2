"""SeLoger (France), through the user's own Chrome only: the site refuses programs.

In Chrome (see chrome.py), CHROME_JS reads the results pages the site's own search loads
(/classified-search, with the same filters as its search form), takes the listings from the
data embedded in each page, then reads the own page of a few new listings (full description,
features, rent breakdown, energy rating) and sends it all to the local server.
"""
from __future__ import annotations

import re

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, to_float
from ..villes import district_for

NAME = "seloger"
PAYS = "fr"
CHROME = True
BASE = "https://www.seloger.com"
PER_PAGE = 30

# SeLoger's place ids ("AD08FR13752" = Montpellier); others: open the city's search on
# seloger.com, the id ends the address (…/montpellier-34000/ad08fr13752).
LIEUX = {"montpellier": "AD08FR13752"}


def query(crit: dict) -> str:
    q = ["distributionTypes=Rent", "estateTypes=Apartment", "projectTypes=Stock", "order=DateDesc"]
    if crit.get("prix_max"):
        q.append(f"priceMax={int(crit['prix_max'])}")
    if crit.get("prix_min"):
        q.append(f"priceMin={int(crit['prix_min'])}")
    if crit.get("chambres_min"):
        q.append(f"numberOfRoomsMin={int(crit['chambres_min']) + 1}")      # "pièces": T2 = 2
    if crit.get("chambres_max") is not None:
        q.append(f"numberOfRoomsMax={int(crit['chambres_max']) + 1}")
    return "&".join(q)


def place_id(cfg: dict) -> str:
    ville = cfg.get("ville") or {}
    pid = (cfg["sources"].get(NAME) or {}).get("lieu") or ville.get("seloger") or LIEUX.get(cfg.get("_id") or "")
    if not pid:
        raise SourceNotConfigured("lieu SeLoger inconnu : ouvrez la recherche de la ville sur seloger.com et "
                                  "copiez la fin de l'adresse (ex. ad08fr13752) dans sources.seloger.lieu")
    return str(pid).upper()


def chrome_url(cfg: dict) -> str:
    return f"{BASE}/classified-search?{query(cfg['recherche'])}&locations={place_id(cfg)}"


def chrome_params(cfg: dict, store) -> dict:
    scfg = cfg["sources"].get(NAME) or {}
    return {"__QUERY__": query(cfg["recherche"]), "__LIEU__": place_id(cfg),
            "__CONNUS__": sorted(store.detail_ids(NAME)), "__FICHES__": int(scfg.get("fiches_chrome") or 15)}


# Runs on the classified-search page, after chrome.COMMON_JS (blocked, get, send).
CHROME_JS = r"""
  const Q = __QUERY__, LIEU = __LIEU__, KNOWN = new Set(__CONNUS__), MAXF = __FICHES__;
  const serp = d => { const sc = [...d.scripts].map(s => s.textContent).find(s => s.includes('__UFRN_FETCHER__')); const m = sc && sc.match(/JSON\.parse\(("(?:[^"\\]|\\.)*")\)/); try { return m ? JSON.parse(JSON.parse(m[1])).data['classified-serp-data'] : null; } catch (e) { return null; } };
  const row = c => { const h = c.hardFacts || {}, r = c.rawData || {}, a = (c.location || {}).address || {}, p = c.provider || {}, md = c.mainDescription || {}, im = ((c.gallery || {}).images || [])[0];
    return {id: c.id, url: (c.url || '').split('?')[0], titre: h.title, accroche: md.headline, texte: md.description, prix: r.price, cc: (h.price || {}).additionalInformation, surface: (r.surface || {}).main, pieces: r.nbroom, chambres: r.nbbedroom, cp: a.zipCode, ville: a.city, quartier: a.district, dpe: c.energyClass, pro: c.type, agence: (p.intermediaryCard || {}).title, particulier: p.isPrivateOwner, image: im ? im.url.split('?')[0] : '', date: (c.metadata || {}).creationDate, honoraires: (c.tags || {}).hasBrokerageFee, faits: h.keyfacts}; };
  const leaves = (d, id) => { const e = d.querySelector('[data-testid="' + id + '"]'); if (!e) return []; const out = []; for (const x of e.querySelectorAll('*')) { if (x.children.length || /^(button|svg)$/i.test(x.tagName)) continue; const v = x.textContent.replace(/\s+/g, ' ').trim(); if (v && v !== out[out.length - 1]) out.push(v); } return out.slice(0, 40); };
  if (blocked(document)) return done({blocage: true});
  let rows = [], pages = 0, stop = false, fiches = {};
  for (let p = 1; p <= N; p++) {
    const d = p === 1 ? document : await get('/classified-search?' + Q + '&locations=' + LIEU + '&page=' + p);
    if (!d) break;
    if (blocked(d)) { stop = true; break; }
    const S = serp(d);
    if (!S || !S.classifieds) break;
    const r = S.classifieds.map(id => S.classifiedsData[id]).filter(Boolean).map(row);
    if (!r.length) break;
    rows = rows.concat(r); pages = p;
    if (p * 30 >= (S.totalCount || 0)) break;
  }
  for (const r of (stop ? [] : rows.filter(r => !KNOWN.has(r.id)).slice(0, MAXF))) {
    const d = await get(r.url);
    if (d === undefined) break;
    if (!d) { fiches[r.id] = {texte: ''}; continue; }
    if (blocked(d)) { stop = true; break; }
    const t = d.querySelector('[data-testid="cdp-main-description-expandable-text"]');
    fiches[r.id] = {texte: t ? t.textContent.trim().slice(0, 8000) : '', caracteristiques: leaves(d, 'cdp-features'), prix: leaves(d, 'cdp-price'), energie: leaves(d, 'cdp-energy')};
  }
  send({annonces: JSON.stringify(rows), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: rows.length, fiches: Object.keys(fiches).length});
"""


def _pairs(items: list[str], skip: set[str]) -> list[str]:
    """["Loyer charges comprises", "920 €", "920 €/mois", "Dépôt de garantie", "838 €"]
    -> ["Loyer charges comprises : 920 €", "Dépôt de garantie : 838 €"]."""
    out, label = [], None
    for it in items:
        it = clean(it)
        if not it or it in skip or it.lower().startswith("voir "):
            continue
        is_value = bool(re.search(r"\d", it)) and len(it) < 30 or re.fullmatch(r"[A-G]", it)
        if is_value:
            if label:
                out.append(f"{label} : {it}")
                label = None
            continue
        if label:
            out.append(label)
        if re.search(r"\d", it):       # a sentence with its own figures ("loyer de référence … 886 €.")
            out.append(it)
            label = None
        else:
            label = it
    if label:
        out.append(label)
    return out


_SKIP = {"Détails des coûts", "dont", "Performance énergétique", "Caractéristiques", "Voir plus"}


def fiche_lines(f: dict) -> list[str]:
    lines = _pairs(f.get("prix") or [], _SKIP) + _pairs(f.get("energie") or [], _SKIP)
    lines = [l.replace("Diagnostic de performance énergétique (DPE)", "DPE")
              .replace("Indice d'émission de gaz à effet de serre (GES)", "GES") for l in lines]
    feats = [clean(x) for x in f.get("caracteristiques") or [] if x not in _SKIP and not str(x).startswith("Voir ")]
    return list(dict.fromkeys(lines + feats))


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid or not r.get("url"):
        return None
    pieces = to_float(r.get("pieces"))
    rooms = to_float(r.get("chambres"))
    if rooms is None and pieces is not None:
        rooms = max(0, pieces - 1)
    size = to_float(r.get("surface"))
    quartier = clean(r.get("quartier") or "")
    texte = clean(r.get("texte") or "")
    head = clean(r.get("accroche") or "")
    title = " — ".join(x for x in [head or clean(r.get("titre") or ""), quartier] if x)
    fiche = [x for x in [
        f"Loyer {r['cc']}" if r.get("cc") else "",
        f"DPE : {r['dpe']}" if r.get("dpe") else "",
        "Honoraires d'agence" if r.get("honoraires") else "",
        "Particulier" if r.get("particulier") else (f"Agence : {r['agence']}" if r.get("agence") else ""),
    ] if x]
    return Listing(
        source=NAME, source_id=rid, url=r["url"], title=title, price=to_float(r.get("prix")),
        size=size, rooms=int(rooms) if rooms is not None else None,
        address=" ".join(x for x in [str(r.get("cp") or ""), r.get("ville") or ""] if x),
        neighborhood=quartier, district=district_for(ville, quartier, texte[:300]),
        image=r.get("image") or "", description=texte,
        features=detect_features(f"{head} {texte} {' '.join(r.get('faits') or [])}"),
        published=str(r.get("date") or "")[:19], fiche=fiche,
    )


def import_payload(cfg: dict, rows: list, fiches: dict) -> dict:
    from ..importer import import_listings
    ville = cfg.get("ville") or {}
    found = [l for l in (to_listing(r, ville) for r in rows if isinstance(r, dict)) if l]
    details = {str(k): ((v.get("texte") or "").strip(), fiche_lines(v))
               for k, v in (fiches or {}).items() if isinstance(v, dict)}
    return import_listings(cfg, NAME, found, details)


def fetch(cfg: dict, session, **_) -> list[Listing]:
    raise SourceNotConfigured("lu seulement via votre Chrome, par le serveur (python -m bcn_pisos serveur)")
