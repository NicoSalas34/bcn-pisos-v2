"""Leboncoin (France), through the user's own Chrome only: the site refuses programs, and often
shows a verification (DataDome) even to a real browser. The import then stops without touching
it; passing it once by hand in Chrome is usually enough for a while.

In Chrome (see chrome.py), CHROME_JS reads the listings from the data embedded in the results
page (__NEXT_DATA__: full description, position, attributes), then the next pages.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from ..models import Listing, SourceNotConfigured
from ..parsing import clean, detect_features, to_float
from ..villes import district_for

NAME = "leboncoin"
PAYS = "fr"
CHROME = True
BASE = "https://www.leboncoin.fr"


def chrome_url(cfg: dict) -> str:
    crit = cfg["recherche"]
    ville = cfg.get("ville") or {}
    scfg = cfg["sources"].get(NAME) or {}
    lieu = scfg.get("lieu") or f"{ville.get('geocodage') or ville['nom']}_{ville.get('code_postal') or ''}".rstrip("_")
    q = ["category=10", f"locations={quote(lieu)}", "real_estate_type=2", "sort=time", "order=desc"]
    if crit.get("prix_max"):
        q.append(f"price={int(crit.get('prix_min') or 0) or 'min'}-{int(crit['prix_max'])}")
    if crit.get("chambres_min") or crit.get("chambres_max") is not None:
        lo = int(crit.get("chambres_min") or 0) + 1
        hi = int(crit["chambres_max"]) + 1 if crit.get("chambres_max") is not None else "max"
        q.append(f"rooms={lo}-{hi}")
    return f"{BASE}/recherche?" + "&".join(q)


def chrome_params(cfg: dict, store) -> dict:
    scfg = cfg["sources"].get(NAME) or {}
    return {"__CONNUS__": sorted(store.detail_ids(NAME)), "__FICHES__": int(scfg.get("fiches_chrome") or 20)}


# Runs on the results page, after chrome.COMMON_JS (blocked, get, send).
CHROME_JS = r"""
  const KNOWN = new Set(__CONNUS__), MAXF = __FICHES__;
  const attrs = a => { const at = {}; (a.attributes || []).forEach(x => { at[x.key] = x.value_label || x.value; }); return at; };
  const data = d => { const s = d.getElementById('__NEXT_DATA__'); try { const p = JSON.parse(s.textContent).props.pageProps; return p.searchData || (p.initialProps || {}).searchData || null; } catch (e) { return null; } };
  const row = a => { const l = a.location || {}, im = a.images || {}, at = attrs(a);
    return {id: a.list_id, url: (a.url || '').split('?')[0], titre: a.subject, texte: a.body, prix: (a.price || [])[0], ville: l.city || l.city_label, cp: l.zipcode, quartier: l.district || '', lat: l.lat, lng: l.lng, attrs: at, image: ((im.urls_large || im.urls || [])[0] || im.thumb_url || '').split('?')[0], pro: (a.owner || {}).type, date: a.first_publication_date}; };
  if (blocked(document) || document.querySelector('iframe[src*="captcha-delivery"]')) return done({blocage: true});
  let rows = [], pages = 0, stop = false, d = document, fiches = {};
  for (let p = 1; p <= N; p++) {
    if (p > 1) { const u = new URL(location.href); u.searchParams.set('page', p); d = await get(u.pathname + u.search); }
    if (!d) break;
    if (blocked(d) || d.querySelector('iframe[src*="captcha-delivery"]')) { stop = true; break; }
    const S = data(d);
    if (!S || !(S.ads || []).length) break;
    rows = rows.concat(S.ads.map(row)); pages = p;
    if (rows.length >= (S.total || 0)) break;
  }
  for (const r of (stop ? [] : rows.filter(r => !r.texte && !KNOWN.has(String(r.id))).slice(0, MAXF))) {
    const p = await get(r.url);
    if (p === undefined) break;
    if (!p) { fiches[r.id] = {texte: ''}; continue; }
    if (blocked(p) || p.querySelector('iframe[src*="captcha-delivery"]')) { stop = true; break; }
    let ad = null; try { ad = JSON.parse(p.getElementById('__NEXT_DATA__').textContent).props.pageProps.ad; } catch (e) {}
    fiches[r.id] = ad ? {texte: (ad.body || '').slice(0, 8000), attrs: attrs(ad), pro: (ad.owner || {}).type} : {texte: ''};
  }
  send({annonces: JSON.stringify(rows), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: rows.length, fiches: Object.keys(fiches).length});
"""


def _num(v) -> float | None:
    """Leboncoin gives some figures as labels ("2 pièces", "50 m²", "45 €")."""
    m = re.search(r"\d+(?:[.,]\d+)?", str(v or "").replace("\u202f", "").replace(" ", ""))
    return to_float(m.group().replace(",", ".")) if m else None


def _eur(v) -> str:
    n = _num(v)
    return f"{int(round(n))} €" if n is not None else ""


def to_listing(r: dict, ville: dict) -> Listing | None:
    rid = str(r.get("id") or "")
    if not rid:
        return None
    at = r.get("attrs") or {}
    pieces = _num(at.get("rooms"))
    rooms = _num(at.get("bedrooms")) if at.get("bedrooms") is not None else (
        max(0, pieces - 1) if pieces is not None else None)
    size = _num(at.get("square"))
    texte = (r.get("texte") or "").strip()
    quartier = clean(r.get("quartier") or "")
    furnished = str(at.get("furnished") or "").lower()
    fiche = fiche_lines(at, r.get("pro"))
    feats = detect_features(f"{r.get('titre') or ''} {texte}")
    if furnished == "meublé" and "meublé" not in feats:
        feats.append("meublé")
    if furnished == "non meublé" and "meublé" in feats:
        feats.remove("meublé")
    lat, lon = to_float(r.get("lat")), to_float(r.get("lng"))
    return Listing(
        source=NAME, source_id=rid, url=r.get("url") or f"{BASE}/ad/locations/{rid}",
        title=clean(r.get("titre") or ""), price=to_float(r.get("prix")), size=size,
        rooms=int(rooms) if rooms is not None else None,
        address=" ".join(x for x in [str(r.get("cp") or ""), re.sub(r"\s*\d{5}.*$", "", r.get("ville") or "")] if x),
        neighborhood=quartier, district=district_for(ville, quartier, r.get("titre") or "", texte[:300]),
        lat=lat, lon=lon, geo_precision="quartier" if lat is not None else "",   # Leboncoin blurs the position
        image=r.get("image") or "", description=texte, features=feats,
        published=str(r.get("date") or "")[:19], fiche=fiche,
    )


def fiche_lines(at: dict, pro: str | None = None) -> list[str]:
    """The listing's facts, from Leboncoin's attributes (more of them on its own page)."""
    furnished = str(at.get("furnished") or "").lower()
    yes = lambda k: str(at.get(k) or "").lower() in ("1", "oui", "true")
    return [x for x in [
        "Charges comprises" if str(at.get("charges_included") or "").lower() in ("1", "oui") else
        "Charges non comprises" if str(at.get("charges_included") or "").lower() in ("2", "non") else "",
        f"Charges : {_eur(at['monthly_charges'])}" if _eur(at.get("monthly_charges")) else "",
        f"Dépôt de garantie : {_eur(at['security_deposit'])}" if _eur(at.get("security_deposit")) else "",
        f"DPE : {at['energy_rate']}" if at.get("energy_rate") else "",
        f"GES : {at['ges']}" if at.get("ges") else "",
        at.get("furnished") if furnished in ("meublé", "non meublé") else "",
        f"Étage : {at['floor_number']}" if at.get("floor_number") else "",
        f"Disponible : {at['available_date']}" if at.get("available_date") else "",
        f"Salles d'eau : {at['nb_shower_room']}" if at.get("nb_shower_room") else "",
        f"Chauffage : {at['heating_mode']}" if at.get("heating_mode") else "",
        "Ascenseur" if yes("elevator") else "",
        f"Parking : {at['nb_parkings']}" if _num(at.get("nb_parkings")) else "",
        f"Construit en {at['building_year']}" if at.get("building_year") else "",
        f"Honoraires : {at['fees_at_the_expanse_of']}" if at.get("fees_at_the_expanse_of") else "",
        f"Particularités : {at['specificities']}" if at.get("specificities") else "",
        "Particulier" if pro == "private" else "Professionnel" if pro == "pro" else "",
    ] if x]


def import_payload(cfg: dict, rows: list, fiches: dict) -> dict:
    from ..importer import import_listings
    ville = cfg.get("ville") or {}
    found = [l for l in (to_listing(r, ville) for r in rows if isinstance(r, dict)) if l]
    details = {str(k): ((v.get("texte") or "").strip(), fiche_lines(v.get("attrs") or {}, v.get("pro")))
               for k, v in (fiches or {}).items() if isinstance(v, dict)}
    return import_listings(cfg, NAME, found, details)


def fetch(cfg: dict, session, **_) -> list[Listing]:
    raise SourceNotConfigured("lu seulement via votre Chrome, par le serveur (python -m bcn_pisos serveur)")
