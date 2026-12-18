"""Ouest-France Immo (France), through the user's own Chrome only: the site refuses programs.
Agencies and LocService publish there.

In Chrome (see chrome.py), CHROME_JS reads the city's listing pages (/immobilier/location/appartement/
<ville>-<dép>-<insee>/, then "?page=2"…: robots.txt closes its search pages /louer/ but not these),
newest first. Each card carries the full description and the site's own data (agency, furnished,
shared flat); the own page of a few new listings adds the charges, the energy rating and the
features.
"""
from __future__ import annotations

import re

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, normalize, parse_size, to_float
from ..villes import district_for

NAME = "ouestfrance"
PAYS = "fr"
CHROME = True
BASE = "https://www.ouestfrance-immo.com"


def place(cfg: dict) -> str:
    """"montpellier-34-34172": city, département, INSEE code."""
    lieu = (cfg["sources"].get(NAME) or {}).get("lieu")
    if lieu:
        return str(lieu)
    ville = cfg.get("ville") or {}
    insee, cp = str(ville.get("code_insee") or ""), str(ville.get("code_postal") or "")
    if not insee:
        raise SourceNotConfigured("lieu Ouest-France Immo inconnu : indiquez ville.code_insee, ou "
                                  "sources.ouestfrance.lieu (ex. montpellier-34-34172)")
    name = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
    return f"{name}-{(cp or insee)[:2]}-{insee}"


def chrome_url(cfg: dict) -> str:
    return f"{BASE}/immobilier/location/appartement/{place(cfg)}/"


def chrome_params(cfg: dict, store) -> dict:
    scfg = cfg["sources"].get(NAME) or {}
    return {"__CONNUS__": sorted(store.detail_ids(NAME)), "__FICHES__": int(scfg.get("fiches_chrome") or 10),
            "__PRIXMAX__": int((cfg.get("recherche") or {}).get("prix_max") or 0)}


# Runs on the first listing page, after chrome.COMMON_JS (blocked, get, send).
CHROME_JS = r"""
  const KNOWN = new Set(__CONNUS__), MAXF = __FICHES__, PMAX = __PRIXMAX__;
  const cheap = r => { const v = parseInt(String(r.prix).split('€')[0].replace(/\D/g, '')); return !PMAX || !v || v <= PMAX; };
  const txt = e => e ? e.textContent.replace(/\s+/g, ' ').trim() : '';
  const cards = d => [...d.querySelectorAll('a.annLink')].map(a => {
    let p = {}; try { p = JSON.parse(a.getAttribute('data-trk-payload') || '{}').annonce || {}; } catch (e) {}
    const href = (a.getAttribute('href') || '').split('?')[0], m = href.match(/-(\d+)\.htm$/); if (!m) return null;
    const im = a.querySelector('img'), cl = p.client || {}, li = p.lieu || {};
    return {id: m[1], url: 'https://www.ouestfrance-immo.com' + href, titre: txt(a.querySelector('.annTitre')), ville: txt(a.querySelector('.annVille')),
            cp: li.cp || '', quartier: li.quartier || '', texte: (a.querySelector('.annTexte') || {}).textContent || '',
            prix: txt(a.querySelector('[class*=Prix], [class*=prix]')), crit: [...a.querySelectorAll('.unit')].map(u => txt(u.parentElement)),
            date: txt(a.querySelector('.annDebAff')), agence: cl.libelle || '', meuble: !!p.meuble, colocation: !!p.colocation, type: p.typ_encode || '',
            image: im ? (im.getAttribute('src') || im.getAttribute('data-src') || '').split('?')[0] : ''};
  }).filter(Boolean);
  if (blocked(document)) return done({blocage: true});
  let rows = [], pages = 0, stop = false, fiches = {};
  const seen = new Set();
  for (let p = 1; p <= N; p++) {
    const d = p === 1 ? document : await get(location.pathname + '?page=' + p);
    if (!d) break;
    if (blocked(d)) { stop = true; break; }
    const r = cards(d).filter(x => !seen.has(x.id));
    if (!r.length) break;
    r.forEach(x => seen.add(x.id));
    rows = rows.concat(r); pages = p;
  }
  for (const r of (stop ? [] : rows.filter(r => !KNOWN.has(r.id) && cheap(r)).slice(0, MAXF))) {
    const d = await get(r.url);
    if (d === undefined) break;
    if (!d) { fiches[r.id] = {texte: ''}; continue; }
    if (blocked(d)) { stop = true; break; }
    fiches[r.id] = {texte: ((d.querySelector('.detail-description__content') || {}).textContent || '').trim().slice(0, 8000),
                    infos: [...d.querySelectorAll('.detail-info__label')].map(e => txt(e.parentElement)).slice(0, 30),
                    dpe: txt(d.querySelector('.detail-diagnostics')).slice(0, 200)};
  }
  send({annonces: JSON.stringify(rows), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: rows.length, fiches: Object.keys(fiches).length});
"""


def _crit(crit: list[str], unit: str) -> float | None:
    for c in crit or []:
        m = re.match(r"\s*([\d.,]+)\s*" + unit, c or "")
        if m:
            return to_float(m.group(1).replace(",", "."))
    return None


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid or not r.get("url"):
        return None
    if r.get("colocation"):            # a room in a shared flat, priced per room
        return None
    texte = (r.get("texte") or "").strip()
    titre = clean(r.get("titre") or "")
    size = _crit(r.get("crit"), "m²") or parse_size(texte[:300])
    rooms = _crit(r.get("crit"), "chb")
    m = re.search(r"\bT(\d)\b|(\d+)\s*pi[eè]ces?", titre, re.I)
    pieces = int(m.group(1) or m.group(2)) if m else None
    if rooms is None and pieces is not None:
        rooms = max(0, pieces - 1)
    if rooms is None and re.search(r"studio", titre, re.I):
        rooms = 0
    d = re.fullmatch(r"(\d\d)/(\d\d)/(\d\d)", r.get("date") or "")
    fiche = [x for x in [
        "Meublé" if r.get("meuble") else "",
        f"Publiée le {d.group(1)}/{d.group(2)}/20{d.group(3)}" if d else "",
        f"Agence : {clean(r['agence'])}" if r.get("agence") else "",
    ] if x]
    quartier = clean(r.get("quartier") or "")
    return Listing(
        source=NAME, source_id=rid, url=r["url"],
        title=" — ".join(x for x in [titre, clean(r.get("ville") or "")] if x),
        price=to_float(re.sub(r"[^\d]", "", (r.get("prix") or "").split("€")[0]) or None),
        size=size, rooms=int(rooms) if rooms is not None else None,
        address=" ".join(x for x in [str(r.get("cp") or ""), clean(r.get("ville") or "")] if x),
        neighborhood=quartier, district=district_for(ville, quartier, texte[:400]),
        image=r.get("image") or "", description=texte, features=detect_features(f"{titre} {texte}"),
        published=f"20{d.group(3)}-{d.group(2)}-{d.group(1)}" if d else "", fiche=fiche,
    )


def fiche_lines(f: dict) -> list[str]:
    out = [clean(x) for x in f.get("infos") or [] if clean(x)]
    m = re.search(r"DPE\s+([A-G])\b(.*?kWh[^ ]*\s*\.?an)?", f.get("dpe") or "")
    if m:
        out.append(f"DPE : {m.group(1)}" + (f" ({clean(m.group(2))})" if m.group(2) else ""))
    return list(dict.fromkeys(out))


def import_payload(cfg: dict, rows: list, fiches: dict) -> dict:
    from ..importer import import_listings
    ville = cfg.get("ville") or {}
    found = [l for l in (to_listing(r, ville) for r in rows if isinstance(r, dict)) if l]
    details = {str(k): ((v.get("texte") or "").strip(), fiche_lines(v))
               for k, v in (fiches or {}).items() if isinstance(v, dict)}
    return import_listings(cfg, NAME, found, details)


def fetch(cfg: dict, session, **_) -> list[Listing]:
    raise SourceNotConfigured("lu seulement via votre Chrome, par le serveur (python -m bcn_pisos serveur)")
