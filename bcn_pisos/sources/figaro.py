"""Figaro Immobilier (France), through the user's own Chrome only: the site refuses programs
(Cloudflare). Many agencies publish there.

In Chrome (see chrome.py), CHROME_JS takes the listings from the data the results page embeds
(__NUXT_DATA__: price, surface, rooms, energy rating, agency, full description), up to the budget
(?priceMax=), then the next pages (&page=N, `pages_chrome`). Then the own page of a few new
listings gives the rent breakdown, deposit and fees.
"""
from __future__ import annotations

import re

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, normalize, to_float
from ..villes import district_for

NAME = "figaro"
PAYS = "fr"
CHROME = True
BASE = "https://immobilier.lefigaro.fr"


def place(cfg: dict) -> str:
    """"montpellier+34000", as in the site's own addresses."""
    lieu = (cfg["sources"].get(NAME) or {}).get("lieu")
    if lieu:
        return str(lieu)
    ville = cfg.get("ville") or {}
    name = re.sub(r"[^a-z0-9]+", "-", normalize(ville.get("geocodage") or ville["nom"])).strip("-")
    cp = str(ville.get("code_postal") or "")
    return f"{name}+{cp}" if cp else name


def chrome_url(cfg: dict) -> str:
    pmax = (cfg.get("recherche") or {}).get("prix_max")
    return (f"{BASE}/annonces/immobilier-location-appartement-{place(cfg)}.html"
            + (f"?priceMax={int(pmax)}" if pmax else ""))


def chrome_params(cfg: dict, store) -> dict:
    scfg = cfg["sources"].get(NAME) or {}
    return {"__CONNUS__": sorted(store.detail_ids(NAME)), "__FICHES__": int(scfg.get("fiches_chrome") or 10),
            "__PRIXMAX__": int((cfg.get("recherche") or {}).get("prix_max") or 0)}


# Runs on the results page, after chrome.COMMON_JS (blocked, get, send). The data of a page is in
# __NUXT_DATA__ (Nuxt's "devalue" format: a flat array whose objects point to other entries).
CHROME_JS = r"""
  const KNOWN = new Set(__CONNUS__), MAXF = __FICHES__, PMAX = __PRIXMAX__;
  const cheap = r => { const v = Number(r.prix); return !PMAX || !v || v <= PMAX; };
  const txt = e => e ? e.textContent.replace(/\s+/g, ' ').trim() : '';
  const revive = arr => { const memo = new Map(); const h = i => {
      if (typeof i !== 'number' || i < 0) return i === -1 ? undefined : null;
      if (memo.has(i)) return memo.get(i);
      const v = arr[i];
      if (v === null || typeof v !== 'object') { memo.set(i, v); return v; }
      if (Array.isArray(v)) {
        if (typeof v[0] === 'string') {
          if (/^(Reactive|ShallowReactive|Ref|ShallowRef|EmptyRef|EmptyShallowRef|NuxtError)$/.test(v[0])) { const r = h(v[1]); memo.set(i, r); return r; }
          if (v[0] === 'Date') { memo.set(i, v[1]); return v[1]; }
          if (v[0] === 'Set' || v[0] === 'Map') { const r = v.slice(1).map(h); memo.set(i, r); return r; }
          if (v[0] === 'null') { const o = {}; memo.set(i, o); for (let k = 1; k < v.length; k += 2) o[v[k]] = h(v[k + 1]); return o; }
        }
        const a = []; memo.set(i, a); v.forEach(x => a.push(h(x))); return a;
      }
      const o = {}; memo.set(i, o); for (const k in v) o[k] = h(v[k]); return o; };
    return h(0); };
  const find = (o, depth) => { if (!o || typeof o !== 'object' || depth > 6) return null; if (o.classifiedsListResponse) return o.classifiedsListResponse; for (const k in o) { const r = find(o[k], depth + 1); if (r) return r; } return null; };
  const list = d => { const s = d.getElementById('__NUXT_DATA__'); try { return s ? find(revive(JSON.parse(s.textContent)), 0) : null; } catch (e) { return null; } };
  const row = c => { const l = c.location || {}, cl = c.client || {}, dp = c.dpe || {}, ph = ((c.images || {}).photos || [])[0];
    return {id: c.id, url: c.recordLink, prix: c.price, surface: c.area, pieces: (c.roomCount || [])[0], chambres: c.bedroomCount, type: c.type,
            ville: l.city || c.locationNormalized, cp: l.postalCode, lat: l.latitude, lng: l.longitude, quartier: l.district || '',
            dpe: dp.energyCategory, ges: dp.gesCategory, agence: cl.name || cl.brandName, origine: c.origin, date: c.firstPublicationDate,
            texte: c.description, options: c.options || [], meuble: c.isFurnished,
            image: ph ? ((ph.url || {}).medium || (ph.url || {}).large || '').split('?')[0] : ''}; };
  if (blocked(document)) return done({blocage: true});
  const R = list(document) || ((window.__NUXT__ || {}).data || {}).classifiedsListResponse;
  if (!R || !R.classifieds) return done({blocage: false, pages: 0, annonces: 0});
  let rows = R.classifieds.map(row), pages = 1, stop = false;
  const last = Math.min(N, ((R.pagination || {}).totalPage) || 1);
  while (pages < last) {
    const u = new URL(location.href); u.searchParams.set('page', pages + 1);
    const d = await get(u.href);
    if (!d) break;
    if (blocked(d)) { stop = true; break; }
    const P = list(d);
    if (!P || !P.classifieds || !P.classifieds.length) break;
    rows = rows.concat(P.classifieds.map(row)); pages += 1;
  }
  const seen = new Set(); rows = rows.filter(r => !seen.has(r.id) && seen.add(r.id));
  let fiches = {};
  for (const r of (stop ? [] : rows).filter(r => !KNOWN.has(String(r.id)) && cheap(r)).slice(0, MAXF)) {
    const d = await get(r.url);
    if (d === undefined) break;
    if (!d) { fiches[r.id] = {texte: ''}; continue; }
    if (blocked(d)) { stop = true; break; }
    fiches[r.id] = {texte: txt(d.querySelector('.classified-description')).slice(0, 8000),
                    prix: [...d.querySelectorAll('.item-about-price')].map(txt),
                    cles: [...d.querySelectorAll('.key__container')].map(txt),
                    caracteristiques: [...d.querySelectorAll('[class*=feature] li')].map(txt).slice(0, 30)};
  }
  send({annonces: JSON.stringify(rows), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: rows.length, fiches: Object.keys(fiches).length});
"""


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid or not r.get("url"):
        return None
    if r.get("type") and r["type"] not in ("appartement", "studio", "loft", "duplex"):
        return None
    pieces = to_float(r.get("pieces"))
    rooms = to_float(r.get("chambres"))
    if rooms is None and pieces is not None:
        rooms = max(0, pieces - 1)
    texte = clean(r.get("texte") or "")
    quartier = clean(r.get("quartier") or "")
    size = to_float(r.get("surface"))
    title = " ".join(x for x in ["Appartement", f"{int(pieces)} pièces" if pieces else "",
                                 f"{size:g} m²" if size else "", "—", clean(r.get("ville") or "")] if x)
    fiche = [x for x in [
        f"DPE : {r['dpe']}" if r.get("dpe") else "",
        f"GES : {r['ges']}" if r.get("ges") else "",
        f"Publiée le {str(r['date'])[:10]}" if r.get("date") else "",
        "Particulier" if r.get("origine") == "particulier" else (f"Agence : {clean(r['agence'])}" if r.get("agence") else ""),
    ] if x]
    return Listing(
        source=NAME, source_id=rid, url=r["url"], title=title, price=to_float(r.get("prix")),
        size=size, rooms=int(rooms) if rooms is not None else None,
        address=" ".join(x for x in [str(r.get("cp") or ""), re.sub(r"\s*\(\d+\)", "", r.get("ville") or "")] if x),
        neighborhood=quartier, district=district_for(ville, quartier, texte[:400]),
        # the page gives the city's centre for most listings: positioned later from the text
        lat=None, lon=None, image=r.get("image") or "", description=texte,
        features=detect_features(f"{texte} {' '.join(r.get('options') or [])}"),
        published=str(r.get("date") or "")[:19], fiche=fiche,
    )


def fiche_lines(f: dict) -> list[str]:
    out = []
    for x in (f.get("prix") or []) + (f.get("cles") or []) + (f.get("caracteristiques") or []):
        x = clean(x)
        if not x or re.search(r"biens similaires|Voir le bilan|Prix moyen", x):
            continue
        out.append(re.sub(r"^([A-Za-zéèêàç' ]+?)(\d)", r"\1 : \2", x, count=1))
    return list(dict.fromkeys(out))[:30]


def import_payload(cfg: dict, rows: list, fiches: dict) -> dict:
    from ..importer import import_listings
    ville = cfg.get("ville") or {}
    found = [l for l in (to_listing(r, ville) for r in rows if isinstance(r, dict)) if l]
    details = {str(k): ((v.get("texte") or "").strip(), fiche_lines(v))
               for k, v in (fiches or {}).items() if isinstance(v, dict)}
    return import_listings(cfg, NAME, found, details)


def fetch(cfg: dict, session, **_) -> list[Listing]:
    raise SourceNotConfigured("lu seulement via votre Chrome, par le serveur (python -m bcn_pisos serveur)")
