"""Idealista, by two routes that can be combined:

1. the official API (https://developers.idealista.com), with the IDEALISTA_API_KEY and
   IDEALISTA_API_SECRET environment variables;
2. search-result pages read in the user's own browser: sent to `serveur` with the
   "Envoyer à bcn-pisos" bookmarklet (see /idealista on the server), or saved (Ctrl+S)
   into the `dossier_pages` folder.

The website itself is not fetched: it answers automated requests with a Cloudflare
challenge (HTTP 403 "Just a moment..."), even from a home connection.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import requests

from ..config import resolve
from ..models import Listing, SourceBlocked, SourceNotConfigured
from ..parsing import canonical_district, clean, detect_features, guess_district, parse_cards, to_float

NAME = "idealista"
TOKEN_URL = "https://api.idealista.com/oauth/token"
SEARCH_URL = "https://api.idealista.com/3.5/es/search"


def _token(key: str, secret: str, timeout: float) -> str:
    basic = base64.b64encode(f"{quote(key)}:{quote(secret)}".encode()).decode()
    r = requests.post(TOKEN_URL, timeout=timeout,
                      headers={"Authorization": f"Basic {basic}",
                               "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
                      data={"grant_type": "client_credentials", "scope": "read"})
    if r.status_code in (400, 401):
        raise SourceNotConfigured("clés Idealista refusées : vérifiez IDEALISTA_API_KEY / IDEALISTA_API_SECRET")
    r.raise_for_status()
    return r.json()["access_token"]


def to_listing(el: dict) -> Listing:
    url = el.get("url") or f"https://www.idealista.com/inmueble/{el.get('propertyCode')}/"
    district = canonical_district(el.get("district") or "") or guess_district(
        el.get("neighborhood"), el.get("address"))
    desc = clean(el.get("description"))
    feats = detect_features(desc)
    if el.get("hasLift") and "ascenseur" not in feats:
        feats.append("ascenseur")
    if el.get("exterior") and "extérieur" not in feats:
        feats.append("extérieur")
    if (el.get("parkingSpace") or {}).get("hasParkingSpace") and "parking" not in feats:
        feats.append("parking")
    title = clean(el.get("suggestedTexts", {}).get("title")) or clean(
        f"{el.get('propertyType', 'piso').capitalize()} en {el.get('address', '')}")
    return Listing(
        source=NAME,
        source_id=str(el.get("propertyCode")),
        url=url,
        title=title,
        price=to_float(el.get("price")),
        size=to_float(el.get("size")),
        rooms=el.get("rooms"),
        bathrooms=el.get("bathrooms"),
        floor=str(el["floor"]) if el.get("floor") is not None else None,
        address=clean(el.get("address")),
        neighborhood=clean(el.get("neighborhood")),
        district=district,
        lat=to_float(el.get("latitude")),
        lon=to_float(el.get("longitude")),
        image=el.get("thumbnail") or "",
        description=desc,
        features=feats,
    )


BASE = "https://www.idealista.com"
PAYS = "es"
_AD_ID = re.compile(r"/inmueble/(\d+)")


def parse_saved_page(html: str) -> list[Listing]:
    """A results page saved from the browser. Ids match the API's propertyCode."""
    items = parse_cards(html, BASE, NAME, ["article.item", "article[data-element-id]",
                                           "div.item-info-container"],
                        link_filter=r"/inmueble/\d+")
    out = []
    for l in items:
        m = _AD_ID.search(l.url)
        if not m:
            continue
        l.source_id = m.group(1)
        l.url = f"{BASE}/inmueble/{m.group(1)}/"
        if l.rooms is None and re.match(r"\s*estudio\b", l.title or "", re.I):
            l.rooms = 0
        if not l.image.startswith("http") or l.image.startswith(BASE + "/"):
            l.image = ""   # "save complete page" rewrites images to local files
        out.append(l)
    return out


def pages_dir(cfg: dict) -> Path:
    return resolve(cfg, cfg["sources"][NAME].get("dossier_pages") or "data/idealista")


def read_saved_pages(cfg: dict) -> list[Listing] | None:
    """Reads the pages waiting in the folder, then moves them to its `lus/` subfolder.
    Returns None when there is nothing new to read."""
    folder = pages_dir(cfg)
    files = sorted(p for p in folder.glob("*.htm*") if p.is_file()) if folder.exists() else []
    if not files:
        return None
    done = folder / "lus"
    done.mkdir(parents=True, exist_ok=True)
    listings: list[Listing] = []
    for f in files:
        items = parse_saved_page(f.read_text(encoding="utf-8", errors="ignore"))
        print(f"    page enregistrée {f.name} : {len(items)} annonces")
        listings += items
        shutil.move(str(f), done / f.name)
    return listings


def deactivate_cutoff(cfg: dict, started: str) -> str:
    """Pages arrive one at a time, so a listing is only withdrawn once it has not been seen
    for `jours_avant_retrait` days (instead of as soon as one run misses it)."""
    days = float(cfg["sources"][NAME].get("jours_avant_retrait") or 7)
    return min(started, (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds"))


def rows_to_html(rows: list[dict]) -> str:
    """Listings extracted field by field in the browser (see EXTRACT_JS) -> the markup
    parse_saved_page reads, so both routes share one parser."""
    from html import escape as e
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("href"):
            continue
        details = "".join(f'<span class="item-detail">{e(str(d))}</span>' for d in r.get("details") or [])
        out.append(f'<article class="item" data-element-id="{e(str(r.get("id") or ""))}">'
                   f'<img src="{e(str(r.get("img") or ""))}">'
                   f'<a class="item-link" href="{e(str(r["href"]))}">{e(str(r.get("title") or ""))}</a>'
                   f'<span class="item-price">{e(str(r.get("price") or ""))}</span>{details}'
                   f'<div class="item-description">{e(str(r.get("desc") or ""))}</div></article>')
    return "".join(out)


# Runs on an Idealista results page (in the user's own Chrome, see chrome.py): extracts each
# listing's visible fields and posts them to the local bcn-pisos server.
EXTRACT_JS = r"""(async () => {
  const strip = u => (u || '').split('?')[0].split('#')[0];
  const rows = [...document.querySelectorAll('article.item')].map(a => {
    const link = a.querySelector('a.item-link'), img = a.querySelector('picture img, img');
    return {id: a.getAttribute('data-element-id'), href: strip(link && link.getAttribute('href')),
      title: link ? (link.getAttribute('title') || link.innerText).trim() : '',
      price: ((a.querySelector('.item-price') || {}).innerText || '').trim(),
      details: [...a.querySelectorAll('.item-detail')].map(e => e.innerText.trim()),
      desc: ((a.querySelector('.item-description') || {}).innerText || '').trim().slice(0, 600),
      img: strip(img && (img.getAttribute('src') || img.getAttribute('data-src')))};
  });
  const next = document.querySelector('.pagination .next a');
  const blocked = /just a moment|captcha|verify you are human|unusual traffic/i.test(document.title + document.body.innerText.slice(0, 1500));
  let sent = null;
  if (rows.length) {
    try {
      const r = await fetch('__SERVER__/api/import/idealista/json', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({rows})});
      sent = await r.json();
    } catch (e) { sent = {erreur: String(e)}; }
  }
  return JSON.stringify({annonces: rows.length, blocage: blocked, envoi: sent,
                         page_suivante: next ? strip(next.href) : null});
})()"""


def import_rows(cfg: dict, rows: list[dict]) -> dict:
    return import_page(cfg, rows_to_html(rows))


def import_page(cfg: dict, html: str) -> dict:
    """Adds the listings of one results page sent from the browser."""
    from ..filters import apply_criteria, dedupe_within_source
    from ..store import Store, now

    found = dedupe_within_source(parse_saved_page(html))
    kept, dropped = apply_criteria(found, cfg["recherche"])
    from ..geo import fill_missing_positions
    fill_missing_positions(kept, resolve(cfg, "data/geocache.json"), cfg.get("ville"))
    store = Store(resolve(cfg, cfg["sortie"]["base"]))
    started = now()
    stats = store.upsert(kept, started)
    gone = store.deactivate_missing(NAME, deactivate_cutoff(cfg, started)) if found else 0
    return {"trouvees": len(found), "gardees": len(kept), **stats, "retirees": gone,
            "sans_position": sum(l.lat is None for l in kept),
            "ecartees": dict(dropped.most_common())}


def import_details(cfg: dict, fiches: dict) -> int:
    """Full descriptions read on the listings' own pages: {id: {"texte": ..., "fiche": [...]}}."""
    from ..store import Store
    store = Store(resolve(cfg, cfg["sortie"]["base"]))
    n = 0
    for sid, f in (fiches or {}).items():
        if not str(sid).isdigit() or not isinstance(f, dict):
            continue
        texte = str(f.get("texte") or "").strip()[:8000]
        fiche = [clean(str(x)) for x in (f.get("fiche") or []) if str(x).strip()][:40]
        store.save_details(f"{NAME}:{sid}", texte, fiche)
        n += bool(texte)
    return n


def has_api_keys() -> bool:
    return bool(os.environ.get("IDEALISTA_API_KEY") and os.environ.get("IDEALISTA_API_SECRET"))


def fetch(cfg: dict, session, **_) -> list[Listing]:
    key = os.environ.get("IDEALISTA_API_KEY")
    secret = os.environ.get("IDEALISTA_API_SECRET")
    saved = read_saved_pages(cfg)
    if key and secret:
        return fetch_api(cfg, key, secret) + (saved or [])
    if saved is not None:
        return saved
    raise SourceNotConfigured(
        "pas de clés API ni de nouvelle page enregistrée : envoyez vos pages de résultats "
        "avec le bouton « Envoyer à bcn-pisos » (page /idealista du serveur), enregistrez-les "
        f"(Ctrl+S) dans {pages_dir(cfg)}, ou demandez des clés API gratuites "
        "(https://developers.idealista.com/access-request)")


def fetch_api(cfg: dict, key: str, secret: str) -> list[Listing]:
    """At most one reading every `intervalle_api_heures` (the API access has a small monthly
    quota): 3 a day x 1 page = about 90 calls a month. Newest first, so one page is enough."""
    import json
    src = cfg["sources"][NAME]
    crit = cfg["recherche"]
    timeout = cfg["reseau"]["timeout"]
    etat_f = resolve(cfg, "data/idealista_api.json")
    etat = json.loads(etat_f.read_text()) if etat_f.exists() else {}
    heures = float(src.get("intervalle_api_heures") or 0)
    if heures and etat.get("derniere"):
        prochaine = datetime.fromisoformat(etat["derniere"]) + timedelta(hours=heures)
        if datetime.now() < prochaine:
            raise SourceNotConfigured(f"API lue à {etat['derniere'][11:16]}, prochaine lecture après "
                                      f"{prochaine.strftime('%H:%M')} (quota mensuel)")
    etat["derniere"] = datetime.now().isoformat(timespec="seconds")
    etat_f.parent.mkdir(parents=True, exist_ok=True)
    etat_f.write_text(json.dumps(etat))
    token = _token(key, secret, timeout)

    params = {
        "operation": "rent",
        "propertyType": "homes",
        "center": src.get("centre", "41.3874,2.1686"),
        "distance": src.get("distance", 7000),
        "locale": "es",
        "maxItems": 50,
        "order": "publicationDate",
        "sort": "desc",
        "language": "es",
    }
    if crit.get("prix_max"):
        params["maxPrice"] = crit["prix_max"]
    if crit.get("prix_min"):
        params["minPrice"] = crit["prix_min"]
    if crit.get("surface_min"):
        params["minSize"] = crit["surface_min"]
    if crit.get("chambres_min") or crit.get("chambres_max") is not None:
        top = 4 if crit.get("chambres_max") is None else min(4, int(crit["chambres_max"]))
        params["bedrooms"] = ",".join(str(i) for i in range(int(crit["chambres_min"]), top + 1))

    listings: list[Listing] = []
    for page in range(1, int(src.get("max_pages", 2)) + 1):
        params["numPage"] = page
        print(f"    page {page}…")
        r = requests.post(SEARCH_URL, data=params, timeout=timeout,
                          headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 429:
            raise SourceBlocked("quota de l'API Idealista épuisé pour ce mois")
        r.raise_for_status()
        data = r.json()
        listings += [to_listing(el) for el in data.get("elementList", [])]
        if page >= int(data.get("totalPages") or 1):
            break
    return listings
