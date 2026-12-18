"""Is a listing still online? The search reads only the first results pages, so a listing missing
from them is not necessarily let: its own page is opened (a few per search, the least recently
checked first). Removed, redirected elsewhere or marked as no longer available: withdrawn.
Online: kept, and counted as seen. A source can give its own check (`is_online`, e.g. an API)."""
from __future__ import annotations

import html as htmlmod
import re
from urllib.parse import urlparse

import requests

from .http import _BLOCK_MARKERS
from .models import SourceBlocked

# Same wording as the check run in Chrome (chrome.py, COMMON_JS)
GONE = re.compile(
    r"ya no est[aá] (publicado|disponible|activo)|anuncio (no est[aá] disponible|ha sido (dado de baja|"
    r"eliminado|desactivado|retirado)|desactivado)|n'est plus (disponible|en ligne|visible)|"
    r"annonce (a été |est )?(supprimée|désactivée|retirée|expirée)|annonce n'existe plus|"
    r"cette annonce a expiré|no longer available|(?:déjà|été|vient d'être) lou[ée]e?\b|n'est plus à (?:louer|la location)|"
    r"(?:ya |ha sido |ya ha sido |ya está )alquilad[oa]|inmueble alquilado|ya no se alquila|"
    r"has (?:already )?been (?:rented|let)\b", re.I)


def page_text(html: str) -> str:
    """Title and the start of the visible text of a page."""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    body = re.sub(r"<(script|style|noscript|template)\b.*?</\1>", " ", html, flags=re.S | re.I)
    body = htmlmod.unescape(re.sub(r"<[^>]+>", " ", body))
    return ((m.group(1) if m else "") + " " + re.sub(r"\s+", " ", body))[:6000]


def page_online(session, url: str, sid: str) -> bool | None:
    """True online, False gone, None unknown (network error, server error)."""
    session._pause()
    try:
        r = session.s.get(url, timeout=session.timeout, allow_redirects=True)
    except requests.RequestException:
        return None
    if r.status_code in (404, 410):
        return False
    if r.status_code in (401, 403, 405, 429) or any(m in r.text[:20000] for m in _BLOCK_MARKERS):
        raise SourceBlocked(f"HTTP {r.status_code}")
    if not r.ok:
        return None
    if r.history:      # sent elsewhere (the search, the home page): the listing is gone
        a, b = urlparse(url).path.rstrip("/"), urlparse(r.url).path.rstrip("/")
        if a != b and sid not in r.url:
            return False
    return not GONE.search(page_text(r.text))


def check_missing(cfg: dict, name: str, module, session, store, started: str) -> tuple[int, int]:
    """Checks the active listings of a source that this search did not see. Returns
    (checked, withdrawn)."""
    n = (cfg["sources"].get(name) or {}).get("verifications")
    todo = store.to_verify(name, 15 if n is None else int(n), started)
    check = getattr(module, "is_online", None)
    results = {}
    for sid, url in todo:
        try:
            ok = check(session, sid, url) if check else page_online(session, url, sid)
        except SourceBlocked:
            break
        except Exception:      # one odd page must not stop the search
            ok = None
        if ok is not None:
            results[sid] = ok
    online, gone = store.apply_checks(name, results)
    return online + gone, gone
