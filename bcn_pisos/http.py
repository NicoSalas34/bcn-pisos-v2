"""A polite HTTP session: real browser headers, pauses between pages, retries."""
from __future__ import annotations

import random
import time
from pathlib import Path

import requests

from .models import SourceBlocked

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,ca;q=0.8,fr;q=0.7,en;q=0.6",
}

# Markers of an actual challenge page. Do not add "datadome" alone: Pisos.com loads the
# DataDome tag script (js.datadome.co/tags.js) on every normal page.
_BLOCK_MARKERS = ("captcha-delivery", "geo.captcha", "px-captcha",
                  "Access to this page has been denied", "Pardon Our Interruption",
                  "uso indebido", "Verifica que eres humano")


class PoliteSession:
    def __init__(self, delay_min: float = 3, delay_max: float = 7, timeout: float = 25,
                 save_html_dir: str | Path | None = None):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.delay = (delay_min, delay_max)
        self.timeout = timeout
        self._last = 0.0
        self.save_dir = Path(save_html_dir) if save_html_dir else None
        if self.save_dir:
            self.save_dir.mkdir(parents=True, exist_ok=True)

    def _pause(self):
        wait = random.uniform(*self.delay) - (time.time() - self._last)
        if wait > 0 and self._last:
            time.sleep(wait)
        self._last = time.time()

    def get_html(self, url: str, label: str = "page", **kw) -> str:
        for attempt in range(3):
            self._pause()
            try:
                r = self.s.get(url, timeout=self.timeout, **kw)
            except requests.RequestException as exc:
                if attempt == 2:
                    raise
                print(f"    réseau : {exc.__class__.__name__}, nouvel essai…")
                time.sleep(5 * (attempt + 1))
                continue
            if self.save_dir:
                (self.save_dir / f"{label}.html").write_text(r.text, encoding="utf-8")
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                print(f"    HTTP {r.status_code}, pause puis nouvel essai…")
                time.sleep(15 * (attempt + 1))
                continue
            if r.status_code in (401, 403, 405) or any(m in r.text[:20000] for m in _BLOCK_MARKERS):
                raise SourceBlocked(
                    f"le site a refusé la requête (HTTP {r.status_code}, protection anti-robot probable)")
            if r.status_code == 404:
                return ""
            r.raise_for_status()
            return r.text
        raise SourceBlocked("trop de refus successifs")
