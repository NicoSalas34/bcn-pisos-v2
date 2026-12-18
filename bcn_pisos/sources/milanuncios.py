"""Milanuncios (Spain), through the user's own Chrome only: the site refuses programs. Private
owners publish there, next to agencies (most of them through Fotocasa, already read: the
dashboard merges those duplicates).

In Chrome (see chrome.py), CHROME_JS takes the listings from the data the results page embeds
(window.__INITIAL_PROPS__: full description, price, bedrooms, surface), newest first, on the
"up to <budget> €" page of the city, then its next pages (?pagina=N, `pages_chrome`).
"""
from __future__ import annotations

import re

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, to_float
from ..villes import district_for

NAME = "milanuncios"
PAYS = "es"
CHROME = True
BASE = "https://www.milanuncios.com"
LIEUX = {"barcelone": "barcelona-barcelona"}


def chrome_url(cfg: dict) -> str:
    lieu = (cfg["sources"].get(NAME) or {}).get("lieu") or LIEUX.get(cfg.get("_id") or "")
    if not lieu:
        raise SourceNotConfigured("lieu Milanuncios inconnu : ouvrez la ville sur milanuncios.com et copiez "
                                  "la fin de l'adresse (ex. barcelona-barcelona) dans sources.milanuncios.lieu")
    url = f"{BASE}/alquiler-de-pisos-en-{lieu}/"
    pmax = (cfg.get("recherche") or {}).get("prix_max")
    return url + (f"precio/hasta-{int(pmax)}-euros/" if pmax else "")


def chrome_params(cfg: dict, store) -> dict:
    return {}


# Runs on the results page, after chrome.COMMON_JS (blocked, get, send); next pages: ?pagina=N.
CHROME_JS = r"""
  if (blocked(document)) return done({blocage: true});
  const props = d => { const sc = [...d.scripts].map(s => s.textContent).find(s => s.startsWith('window.__INITIAL_PROPS__'));
    const m = sc && sc.match(/JSON\.parse\(("(?:[^"\\]|\\.)*")\)/);
    try { return m ? JSON.parse(JSON.parse(m[1])).adListPagination || null : null; } catch (e) { return null; } };
  const row = a => ({id: a.id, url: 'https://www.milanuncios.com' + (a.url || ''), titre: a.title, entete: a.seoTitle, texte: a.description,
    prix: ((a.price || {}).cashPrice || {}).value, tags: Object.fromEntries((a.tags || []).map(t => [t.type, t.text])),
    ville: ((a.location || {}).city || {}).name, vendeur: a.sellerType, fournisseur: (a.origin || {}).provider || '',
    image: (a.images || [])[0] ? 'https://' + String(a.images[0]).replace(/^https?:\/\//, '') : '', date: a.publishDate});
  const P = props(document);
  let rows = ((P && P.adList) ? P.adList.ads || [] : []).map(row), pages = 1, stop = false;
  const last = Math.min(N, ((P || {}).pagination || {}).totalPages || 1);
  while (rows.length && pages < last) {
    const u = new URL(location.href); u.searchParams.set('pagina', pages + 1);
    const d = await get(u.href);
    if (!d) break;
    if (blocked(d)) { stop = true; break; }
    const Q = props(d), ads = Q && Q.adList ? Q.adList.ads || [] : [];
    if (!ads.length) break;
    rows = rows.concat(ads.map(row)); pages += 1;
  }
  const seen = new Set(); rows = rows.filter(r => !seen.has(r.id) && seen.add(r.id));
  if (rows.length) send({annonces: JSON.stringify(rows), fiches: '{}'});
  return done({blocage: stop, pages: pages, annonces: rows.length});
"""


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid or not r.get("url"):
        return None
    tags = r.get("tags") or {}
    price = to_float(r.get("prix"))
    texte = (r.get("texte") or "").strip()
    titre = clean(r.get("titre") or "")
    dorm = to_float(re.sub(r"[^\d]", "", str(tags.get("dormitorios") or "")) or None)
    size = to_float(re.sub(r"[^\d,.]", "", str(tags.get("metros cuadrados") or "")).replace(",", ".") or None)
    banos = to_float(re.sub(r"[^\d]", "", str(tags.get("baños") or "")) or None)
    fiche = [x for x in [
        "Particular" if r.get("vendeur") == "private" else (f"Profesional : {clean(r['entete'])}" if r.get("entete") else "Profesional"),
        f"Publicado el {str(r['date'])[:10]}" if r.get("date") else "",
    ] if x]
    return Listing(
        source=NAME, source_id=rid, url=r["url"],
        title=" — ".join(x for x in [clean(r.get("entete") or "") if r.get("vendeur") != "private" else "", titre] if x) or titre,
        price=price if price else None, size=size, rooms=int(dorm) if dorm is not None else None,
        bathrooms=int(banos) if banos else None,
        address=", ".join(x for x in [titre, clean(r.get("ville") or "")] if x),
        district=district_for(ville, titre, texte[:400]), image=r.get("image") or "", description=texte,
        features=detect_features(texte), published=str(r.get("date") or "")[:19], fiche=fiche,
    )


def import_payload(cfg: dict, rows: list, fiches: dict) -> dict:
    from ..importer import import_listings
    ville = cfg.get("ville") or {}
    found = [l for l in (to_listing(r, ville) for r in rows if isinstance(r, dict)) if l]
    return import_listings(cfg, NAME, found, {})


def fetch(cfg: dict, session, **_) -> list[Listing]:
    raise SourceNotConfigured("lu seulement via votre Chrome, par le serveur (python -m bcn_pisos serveur)")
