"""PAP (France, de particulier à particulier), through the user's own Chrome only: the site
refuses programs (Cloudflare).

In Chrome (see chrome.py), CHROME_JS reads the city's rental pages (/annonce/locations-appartement-
<ville>-g<id>, then "-2", "-3": the pages robots.txt allows; its filtered and paged addresses with
"?" are not), takes each card, then opens the own page of a few new listings for the full
description, the rent breakdown, the energy rating and the publication date.
"""
from __future__ import annotations

import re

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, parse_size, to_float
from ..villes import district_for

NAME = "pap"
PAYS = "fr"
CHROME = True
BASE = "https://www.pap.fr"

# PAP's place ids: type the city in pap.fr's search box, the id ends the results address
# (…/locations-appartement-montpellier-34-g43621).
LIEUX = {"montpellier": "montpellier-34-g43621"}


def place(cfg: dict) -> str:
    lieu = (cfg["sources"].get(NAME) or {}).get("lieu") or LIEUX.get(cfg.get("_id") or "")
    if not lieu:
        raise SourceNotConfigured("lieu PAP inconnu : cherchez la ville sur pap.fr et copiez la fin de l'adresse "
                                  "(ex. montpellier-34-g43621) dans sources.pap.lieu")
    return str(lieu)


def chrome_url(cfg: dict) -> str:
    return f"{BASE}/annonce/locations-appartement-{place(cfg)}"


def chrome_params(cfg: dict, store) -> dict:
    scfg = cfg["sources"].get(NAME) or {}
    return {"__CONNUS__": sorted(store.detail_ids(NAME)), "__FICHES__": int(scfg.get("fiches_chrome") or 10),
            "__PRIXMAX__": int((cfg.get("recherche") or {}).get("prix_max") or 0)}


# Runs on the first results page, after chrome.COMMON_JS (blocked, get, send).
CHROME_JS = r"""
  const KNOWN = new Set(__CONNUS__), MAXF = __FICHES__, PMAX = __PRIXMAX__;
  const cheap = r => { const v = parseInt(String(r.prix).split('€')[0].replace(/\D/g, '')); return !PMAX || !v || v <= PMAX; };
  const txt = e => e ? e.textContent.replace(/\s+/g, ' ').trim() : '';
  const cards = d => [...d.querySelectorAll('.search-list-item-alt, .search-list-item')].map(e => {
    const a = e.querySelector('a[href^="/annonces/"]'); if (!a) return null;
    const href = a.getAttribute('href').split('?')[0], m = href.match(/-r(\d+)$/); if (!m) return null;
    const t = e.querySelector('.item-title'), lines = t ? t.innerText.split('\n').map(x => x.trim()).filter(Boolean) : [];
    const im = e.querySelector('img');
    return {id: m[1], url: 'https://www.pap.fr' + href, prix: txt(e.querySelector('.item-price')), lieu: lines.find(x => /\(\d{5}\)/.test(x)) || '',
            tags: [...e.querySelectorAll('.item-tags li')].map(txt), texte: txt(e.querySelector('.item-description')),
            image: im ? (im.getAttribute('src') || im.getAttribute('data-src') || '').split('?')[0] : ''};
  }).filter(Boolean);
  if (blocked(document)) return done({blocage: true});
  let rows = [], pages = 0, stop = false, fiches = {};
  const seen = new Set();
  for (let p = 1; p <= N; p++) {
    const d = p === 1 ? document : await get(location.pathname.replace(/-\d+$/, '') + '-' + p);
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
    let ld = {}; for (const s of d.querySelectorAll('script[type="application/ld+json"]')) { try { const j = JSON.parse(s.textContent); if (j['@type'] === 'Product') ld = j; } catch (e) {} }
    const prix = [...d.querySelectorAll('*')].filter(e => !e.children.length && /^(Loyer charges comprises|Dont charges|Dépôt de garantie|Honoraires)/i.test(e.textContent.trim()))
      .map(e => txt(e.parentElement)).slice(0, 6);
    const dpe = d.querySelector('.energy-indice li.active');
    fiches[r.id] = {texte: (ld.description || '').slice(0, 8000), prix: prix, dpe: dpe ? txt(dpe) : '', date: txt(d.querySelector('.item-date')),
                    caracteristiques: (ld.additionalProperty || []).map(x => x.name + ' : ' + x.value)};
  }
  send({annonces: JSON.stringify(rows), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: rows.length, fiches: Object.keys(fiches).length});
"""


def _tag(tags: list[str], word: str) -> float | None:
    for t in tags or []:
        m = re.match(r"\s*(\d+)\s*" + word, t or "", re.I)
        if m:
            return float(m.group(1))
    return None


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid or not r.get("url"):
        return None
    tags = r.get("tags") or []
    pieces, chambres = _tag(tags, "pi[eè]ce"), _tag(tags, "chambre")
    rooms = chambres if chambres is not None else (max(0, pieces - 1) if pieces is not None else None)
    size = next((parse_size(t) for t in tags if "m²" in (t or "")), None)
    lieu = clean(r.get("lieu") or "")
    texte = clean(r.get("texte") or "")
    m = re.search(r"\((\d{5})\)", lieu)
    title = " ".join(x for x in ["Appartement", f"{int(pieces)} pièces" if pieces else "",
                                 f"{int(size)} m²" if size else "", "—", lieu] if x)
    return Listing(
        source=NAME, source_id=rid, url=r["url"], title=title,
        price=to_float(re.sub(r"[^\d,]", "", r.get("prix") or "").replace(",", ".")),
        size=size, rooms=int(rooms) if rooms is not None else None,
        address=" ".join(x for x in [m.group(1) if m else "", re.sub(r"\s*\(\d{5}\).*", "", lieu)] if x),
        district=district_for(ville, texte[:400]), image=r.get("image") or "", description=texte,
        features=detect_features(texte), fiche=["Particulier"],
    )


def fiche_lines(f: dict) -> list[str]:
    out = [clean(x) for x in f.get("prix") or [] if clean(x)]
    if f.get("dpe"):
        out.append(f"DPE : {clean(f['dpe'])}")
    out += [clean(x) for x in f.get("caracteristiques") or [] if clean(x)]
    m = re.search(r"Publié le (.+)$", f.get("date") or "")
    if m:
        out.append(f"Publiée le {clean(m.group(1))}")
    out.append("Particulier")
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

