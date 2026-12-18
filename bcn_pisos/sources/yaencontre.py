"""Yaencontre (Spain), through the user's own Chrome only: the site refuses programs (DataDome).
Agencies and private owners.

In Chrome (see chrome.py), CHROME_JS reads the city's results pages sorted by date
(/alquiler/pisos/<ciudad>/o-recientes, then /pag-2/o-recientes…): the cards (price, bedrooms,
bathrooms, surface, floor, start of the description) and the page's structured data (position,
neighbourhood). Then the own page of a few new listings for the full description. The results
pages give the photo of the first cards only (the others are drawn when shown on screen, never in
the minimized window the extension uses): the photo comes from the listing's own page, read for
the new listings and for a few more without photo at each search, then is kept.
The site has no price filter in its addresses: the search criteria sort them out here.
"""
from __future__ import annotations

import re

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, parse_floor, to_float
from ..villes import district_for

NAME = "yaencontre"
PAYS = "es"
CHROME = True
BASE = "https://www.yaencontre.com"
LIEUX = {"barcelone": "barcelona"}


def place(cfg: dict) -> str:
    lieu = (cfg["sources"].get(NAME) or {}).get("lieu") or LIEUX.get(cfg.get("_id") or "")
    if not lieu:
        raise SourceNotConfigured("lieu Yaencontre inconnu : ouvrez la ville sur yaencontre.com et copiez la fin "
                                  "de l'adresse (ex. barcelona) dans sources.yaencontre.lieu")
    return str(lieu)


def chrome_url(cfg: dict) -> str:
    return f"{BASE}/alquiler/pisos/{place(cfg)}/o-recientes"


def chrome_params(cfg: dict, store) -> dict:
    scfg = cfg["sources"].get(NAME) or {}
    return {"__LIEU__": place(cfg), "__CONNUS__": sorted(store.detail_ids(NAME)),
            "__FICHES__": int(scfg.get("fiches_chrome") or 10),
            "__PHOTOS__": store.images(NAME), "__SANSPHOTO__": int(scfg.get("photos_chrome") or 25),
            "__PRIXMAX__": int((cfg.get("recherche") or {}).get("prix_max") or 0)}


# Runs on the first results page, after chrome.COMMON_JS (blocked, get, send).
CHROME_JS = r"""
  const LIEU = __LIEU__, KNOWN = new Set(__CONNUS__), MAXF = __FICHES__, PMAX = __PRIXMAX__, PHOTOS = __PHOTOS__, MAXP = __SANSPHOTO__;
  const photo = d => { for (const im of d.querySelectorAll('img, source')) for (const k of ['src', 'data-src', 'srcset']) {
      const v = (im.getAttribute(k) || '').trim().split(/[\s,]+/)[0];
      if (/media\.yaencontre\.com\/img\/photo\//.test(v)) return (v.startsWith('//') ? 'https:' + v : v).split('?')[0]; }
    return ''; };
  const cheap = r => { const v = parseInt(String(r.prix).split('€')[0].replace(/\D/g, '')); return !PMAX || !v || v <= PMAX; };
  const txt = e => e ? e.textContent.replace(/\s+/g, ' ').trim() : '';
  const pic = (e, g) => { for (const im of e.querySelectorAll('img, source')) for (const k of ['src', 'data-src', 'data-lazy', 'data-original', 'srcset', 'data-srcset']) {
      const v = (im.getAttribute(k) || '').trim().split(/[\s,]+/)[0];
      if (v && /^(https?:)?\/\//.test(v)) return (v.startsWith('//') ? 'https:' + v : v).split('?')[0]; }
    return g.image || ''; };
  const img1 = x => { const i = Array.isArray(x) ? x[0] : x; return typeof i === 'string' ? i : (i && (i.url || i.contentUrl)) || ''; };
  const geo = d => { const g = {}; for (const s of d.querySelectorAll('script[type="application/ld+json"]')) { try { const j = JSON.parse(s.textContent);
    for (const x of (j['@graph'] || [j])) if (x && x.url && x.geo) g[String(x.url).split('?')[0].split('-').pop()] = {lat: x.geo.latitude, lng: x.geo.longitude, adresse: (x.address || {}).addressLocality || '', pieces: x.numberOfRooms, image: img1(x.image)}; } catch (e) {} } return g; };
  const cards = d => { const G = geo(d); return [...d.querySelectorAll('article')].map(e => {
    const a = e.querySelector('a[href*="/inmueble-"]'); if (!a) return null;
    const href = a.getAttribute('href').split('?')[0], id = href.split('-').pop(); if (!/^\d+$/.test(id)) return null;
    const g = G[id] || {};
    return {id: id, url: 'https://www.yaencontre.com' + href, titre: txt(e.querySelector('h2, h3, [class*=heading-text-xs]')),
            prix: txt(e.querySelector('.price-wrapper')), infos: [...e.querySelectorAll('.media-info span')].map(txt),
            etiquettes: [...e.querySelectorAll('.yae-tag')].map(txt), texte: ((e.querySelector('.description') || {}).textContent || '').trim(),
            lat: g.lat, lng: g.lng, adresse: g.adresse || '',
            image: pic(e, g) || PHOTOS[id] || ''};
  }).filter(Boolean); };
  if (blocked(document)) return done({blocage: true});
  let rows = [], pages = 0, stop = false, fiches = {};
  const seen = new Set();
  for (let p = 1; p <= N; p++) {
    const d = p === 1 ? document : await get('/alquiler/pisos/' + LIEU + '/pag-' + p + '/o-recientes');
    if (!d) break;
    if (blocked(d)) { stop = true; break; }
    const r = cards(d).filter(x => !seen.has(x.id));
    if (!r.length) break;
    r.forEach(x => seen.add(x.id));
    rows = rows.concat(r); pages = p;
  }
  const todo = rows.filter(r => !KNOWN.has(r.id) && cheap(r)).slice(0, MAXF);
  todo.push(...rows.filter(r => !r.image && cheap(r) && !todo.includes(r)).slice(0, MAXP));
  for (const r of (stop ? [] : todo)) {
    const d = await get(r.url);
    if (d === undefined) break;
    if (!d) { fiches[r.id] = {texte: ''}; continue; }
    if (blocked(d)) { stop = true; break; }
    const t = [...d.querySelectorAll('[class*=description]')].map(e => (e.textContent || '').trim()).sort((x, y) => y.length - x.length)[0] || '';
    fiches[r.id] = {texte: t.slice(0, 8000), image: photo(d), caracteristiques: [...d.querySelectorAll('[class*=feature] li, [class*=characteristic] li')].map(txt).slice(0, 30)};
  }
  send({annonces: JSON.stringify(rows), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: rows.length, fiches: Object.keys(fiches).length});
"""


def _info(infos: list[str], pattern: str) -> float | None:
    for i in infos or []:
        m = re.match(r"\s*([\d.,]+)\s*" + pattern, i or "", re.I)
        if m:
            return to_float(m.group(1).replace(".", "").replace(",", "."))
    return None


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid or not r.get("url"):
        return None
    infos = r.get("infos") or []
    texte = (r.get("texte") or "").strip()
    titre = clean(r.get("titre") or "")
    tags = [clean(t) for t in r.get("etiquettes") or [] if clean(t)]
    rooms = _info(infos, r"hab")
    if rooms is None and re.search(r"estudio|loft", titre, re.I):
        rooms = 0
    adresse = clean(r.get("adresse") or "")
    floor = next((parse_floor(t) for t in tags if re.match(r"(Planta|Bajo|Ático|Entresuelo)", t, re.I)), None)
    return Listing(
        source=NAME, source_id=rid, url=r["url"], title=titre,
        price=to_float(re.sub(r"[^\d]", "", (r.get("prix") or "").split("€")[0]) or None),
        size=_info(infos, r"m²"), rooms=int(rooms) if rooms is not None else None,
        bathrooms=int(b) if (b := _info(infos, r"baño")) else None, floor=floor,
        address=adresse, neighborhood=adresse.split(",")[0] if adresse else "",
        district=district_for(ville, adresse, titre, texte[:300]),
        lat=to_float(r.get("lat")), lon=to_float(r.get("lng")), image=r.get("image") or "",
        description=texte, features=detect_features(f"{titre} {texte} {' '.join(tags)}"), fiche=tags[:12],
    )


def import_payload(cfg: dict, rows: list, fiches: dict) -> dict:
    from ..importer import import_listings
    ville = cfg.get("ville") or {}
    fiches = fiches if isinstance(fiches, dict) else {}
    for r in rows:
        f = fiches.get(str(r.get("id"))) if isinstance(r, dict) else None
        if isinstance(f, dict) and f.get("image") and not r.get("image"):
            r["image"] = f["image"]         # the results page draws it only on screen
    found = [l for l in (to_listing(r, ville) for r in rows if isinstance(r, dict)) if l]
    details = {str(k): ((v.get("texte") or "").strip(), [clean(x) for x in v.get("caracteristiques") or [] if clean(x)])
               for k, v in (fiches or {}).items() if isinstance(v, dict)}
    return import_listings(cfg, NAME, found, details)


def fetch(cfg: dict, session, **_) -> list[Listing]:
    raise SourceNotConfigured("lu seulement via votre Chrome, par le serveur (python -m bcn_pisos serveur)")
