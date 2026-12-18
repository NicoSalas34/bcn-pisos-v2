"""Sites that refuse programs (Idealista, SeLoger, Leboncoin, PAP, Milanuncios…), read through the user's own
Chrome, driven by Claude in Chrome.

`serveur` starts a short non-interactive Claude Code session connected to Claude in Chrome
(`claude -p --chrome`), which opens one tab on the site's results page and runs a script there
(COMMON_JS + the site's own part). The script reads the listings, fetches a few next pages the
way the "next page" link does (with pauses), sometimes the own page of a few new listings, and
submits them to this server as a form. Nothing is disguised: it is the user's real Chrome, and
the run stops at the first verification page (captcha, "Just a moment...") without touching it.

Needs: the `claude` command, Google Chrome with the Claude in Chrome extension signed in to the
same account, and `serveur` running on this machine (the form is sent to localhost).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .config import resolve
from .store import Store

TOOLS = ["mcp__claude-in-chrome__tabs_context_mcp", "mcp__claude-in-chrome__tabs_create_mcp",
         "mcp__claude-in-chrome__navigate", "mcp__claude-in-chrome__javascript_tool",
         "mcp__claude-in-chrome__computer", "mcp__claude-in-chrome__tabs_close_mcp"]

# The start of every site's script. The Chrome tool stops a script after 45 s, and reading a few
# pages with pauses takes longer: the work runs in the background of the tab, and POLL_JS
# (called again and again by the model) waits for it, then sends what it read to this server.
# Kept short so the model can pass it verbatim.
COMMON_JS = r"""(() => {
  if (window.__BCN_RUN) return 'BCN_PISOS_EN_COURS';
  window.__BCN_RUN = true;
  const N = __PAGES__;
  const blocked = d => /just a moment|captcha|verify you are human|unusual traffic|vérifions que vous|êtes-vous un robot|pardon our interruption|algo se detuvo/i.test((d.title || '') + ' ' + (d.body ? d.body.textContent.slice(0, 1500) : '')) || !!d.querySelector('iframe[src*="captcha-delivery"], script[src*="captcha-delivery"]');
  const page = t => new DOMParser().parseFromString(t, 'text/html');
  const get = async u => {    // a page; null if missing; a "captcha" page if the site asks for a verification
    await new Promise(r => setTimeout(r, 2000 + Math.random() * 2000));
    try {
      const r = await fetch(u, {credentials: 'include'});
      if (r.ok) return page(await r.text());
      if (r.status !== 403 && r.status !== 429) return null;
      const t = await r.text(), d = page(t);
      return blocked(d) || /captcha-delivery|cf-chl|challenge-platform/.test(t.slice(0, 30000)) ? page('<title>captcha</title>') : null;
    } catch (e) { return undefined; } };
  const done = o => 'BCN_PISOS ' + JSON.stringify(o);
  const send = fields => { window.__BCN_FIELDS = fields; };
  const GONE = /ya no est[aá] (publicado|disponible|activo)|anuncio (no est[aá] disponible|ha sido (dado de baja|eliminado|desactivado|retirado)|desactivado)|n'est plus (disponible|en ligne|visible)|annonce (a été |est )?(supprimée|désactivée|retirée|expirée)|annonce n'existe plus|cette annonce a expiré|no longer available|(?:déjà|été|vient d'être) lou[ée]e?\b|n'est plus à (?:louer|la location)|(?:ya |ha sido |ya ha sido |ya está )alquilad[oa]|inmueble alquilado|ya no se alquila|has (?:already )?been (?:rented|let)\b/i;
  const verify = async r => {
    const V = __VERIF__, out = {}, sent = JSON.stringify(window.__BCN_FIELDS || {});
    if (!V.length || /"blocage":true/.test(r)) return r;
    for (const [id, u] of V) {
      if (sent.includes(id)) continue;
      let url; try { url = new URL(u, location.href); } catch (e) { continue; }
      if (url.origin !== location.origin) continue;
      await new Promise(z => setTimeout(z, 2000 + Math.random() * 2000));
      let res; try { res = await fetch(url.href, {credentials: 'include'}); } catch (e) { break; }
      if (res.status === 404 || res.status === 410) { out[id] = 0; continue; }
      if (!res.ok) { if (res.status === 403 || res.status === 429) break; continue; }
      const d = new DOMParser().parseFromString(await res.text(), 'text/html');
      if (blocked(d)) break;
      d.querySelectorAll('script,style,noscript,template').forEach(e => e.remove());
      const t = (d.title || '') + ' ' + (d.body ? d.body.textContent.replace(/\s+/g, ' ').slice(0, 4000) : '');
      out[id] = GONE.test(t) || (res.redirected && !res.url.includes(id)) ? 0 : 1;
    }
    const n = Object.keys(out).length;
    if (!n) return r;
    window.__BCN_FIELDS = Object.assign(window.__BCN_FIELDS || {}, {verif: JSON.stringify(out)});
    try { const o = JSON.parse(r.slice(10)); o.verifiees = n; o.disparues = Object.values(out).filter(x => !x).length; return done(o); } catch (e) { return r; }
  };
  (async () => {
__BODY__
  })().then(verify).then(r => { window.__BCN = r; }, e => { window.__BCN = done({erreur: String(e).slice(0, 160)}); });
  return 'BCN_PISOS_EN_COURS';
})()"""

# Waits up to 25 s for the background work; when it is over, sends the form and returns the result.
POLL_JS = r"""await (async () => {
  for (let i = 0; i < 25 && !window.__BCN; i++) await new Promise(r => setTimeout(r, 1000));
  if (!window.__BCN) return window.__BCN_RUN ? 'BCN_PISOS_EN_COURS' : 'BCN_PISOS {"erreur": "script absent"}';
  const F = window.__BCN_FIELDS;
  if (F && !window.__BCN_SENT) { window.__BCN_SENT = true; const f = document.createElement('form'); f.method = 'POST'; f.action = '__SERVER__/__RECHERCHE__/api/import/__SITE__'; f.acceptCharset = 'utf-8'; f.style.display = 'none';
    for (const [k, v] of Object.entries({...F, origine: 'chrome'})) { const t = document.createElement('textarea'); t.name = k; t.value = v; f.appendChild(t); }
    document.body.appendChild(f); setTimeout(() => f.submit(), 50); }
  return window.__BCN;
})()"""

# Idealista: page 1 of the results, then the next pages, then the own page of listings whose
# full description is missing (__FICHES__: their ids; the results pages cut the text).
IDEALISTA_JS = r"""
  const IDS = __FICHES__;
  const pick = d => [...d.querySelectorAll('article.item')].map(a => { const c = a.cloneNode(true); c.querySelectorAll('script,style,svg,button').forEach(e => e.remove()); return c.outerHTML; });
  const nextUrl = d => { const a = d.querySelector('.pagination .next a'); return a ? new URL(a.getAttribute('href'), location.href).href : null; };
  if (blocked(document)) return done({blocage: true, pages: 0, annonces: 0});
  let cards = pick(document), pages = 1, next = nextUrl(document), stop = false, fiches = {};
  while (next && pages < N) {
    const d = await get(next);
    if (!d) break;
    if (blocked(d)) { stop = true; break; }
    const c = pick(d);
    if (!c.length) break;
    cards = cards.concat(c); pages += 1; next = nextUrl(d);
  }
  for (const id of (stop ? [] : IDS)) {
    const d = await get('/inmueble/' + id + '/');
    if (d === undefined) break;
    if (!d) { fiches[id] = {texte: '', fiche: []}; continue; }
    if (blocked(d)) { stop = true; break; }
    const t = d.querySelector('.comment');
    fiches[id] = {texte: t ? t.textContent.trim().slice(0, 8000) : '', fiche: [...d.querySelectorAll('.details-property_features li')].map(e => e.textContent.replace(/\s+/g, ' ').trim()).slice(0, 40)};
  }
  if (cards.length || Object.keys(fiches).length) send({html: cards.join(String.fromCharCode(10)), fiches: JSON.stringify(fiches)});
  return done({blocage: stop, pages: pages, annonces: cards.length, fiches: Object.keys(fiches).length});
"""

PROMPT = """You are updating a personal apartment-search dashboard. Use only the Claude in Chrome tools, exactly as follows, then stop.

1. Call tabs_context_mcp with createIfEmpty true, then tabs_create_mcp to open a new tab. Use only that new tab.
2. navigate that tab to: {url}
3. Call javascript_tool (action javascript_exec) on that tab with exactly the code between the markers, copied verbatim. It starts reading in the background and returns BCN_PISOS_EN_COURS.
<<<JS
{js}
JS>>>
4. Call javascript_tool (action javascript_exec) on that tab with exactly this code, copied verbatim:
<<<POLL
{poll}
POLL>>>
   While it returns BCN_PISOS_EN_COURS, call it again with the same code (at most 40 times). Stop as soon as it returns anything else.
5. Call computer with action wait, duration 8, on that tab (the page sends a form to a local server).
6. Close the tab you created with tabs_close_mcp.
7. Reply with one line: the exact text the last call returned (it starts with BCN_PISOS).

Rules: never click, type, or interact with the page in any other way. If the page shows a verification, captcha or "Just a moment", do not try to solve it: close the tab and reply "BCN_PISOS {{"blocage": true}}". If a tool fails twice in a row, close the tab and reply "BCN_PISOS {{"erreur": "<short reason>"}}".
"""

IDEALISTA = "https://www.idealista.com/alquiler-viviendas/"


def search_url(crit: dict, chemin: str | None = None) -> str:
    """Idealista's results, newest first (chemin: the city in the address, e.g. barcelona-barcelona)."""
    path = IDEALISTA + (chemin or "barcelona-barcelona").strip("/") + "/"
    path += f"con-precio-hasta_{int(crit['prix_max'])}/" if crit.get("prix_max") else ""
    return path + "?ordenado-por=fecha-publicacion-desc"




def chrome_sites() -> set[str]:
    """Sites that can be read through Chrome: Idealista, and every module with a CHROME_JS."""
    from .sources import SOURCES
    return {"idealista"} | {n for n, m in SOURCES.items() if hasattr(m, "CHROME_JS")}


def extension_version() -> str:
    """The version in the extension/ folder (Chrome may still run an older one, see background.js)."""
    try:
        path = Path(__file__).resolve().parent.parent / "extension" / "manifest.json"
        return str(json.loads(path.read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError):
        return ""


class Bridge:
    """The tasks of the bcn-pisos extension (extension/): it asks for one every 30 s
    (GET /api/chrome/tache), reads the site in a background tab of the user's Chrome without any
    model, posts the listings to /<id>/api/import/<site>, then the last line (POST /api/chrome/fin).
    Much faster than a Claude in Chrome session (seconds instead of minutes), and free."""

    def __init__(self):
        self._cv = threading.Condition()
        self.waiting: list[dict] = []
        self.taken: dict[str, float] = {}
        self.answers: dict[str, str] = {}
        self.seen = 0.0                  # last time the extension asked
        self.scripts = True              # its "Allow user scripts" switch
        self._n = 0
        self._told = None
        self._old = None                 # (running, on disk) versions already reported

    def connected(self) -> bool:
        return time.time() - self.seen < 75

    def ready(self) -> bool:
        return self.connected() and self.scripts

    def hello(self, scripts: bool, version: str | None = None):
        """Called on every request of the extension (version: None before 1.4, which did not say it)."""
        with self._cv:
            disk = extension_version()
            if disk and version != disk and self._old != (version, disk):
                print(f"  ⚠ Chrome utilise une ancienne version de l'extension bcn-pisos "
                      f"({version or 'avant 1.4'}, dossier : {disk}) : rechargez-la (bouton ⟳ dans chrome://extensions).")
            self._old = (version, disk)
            self.seen, self.scripts = time.time(), scripts
            state = "ok" if scripts else "scripts"
            if state != self._told:
                self._told = state
                print("  Extension Chrome bcn-pisos connectée." if scripts else
                      "  ⚠ Extension Chrome bcn-pisos connectée, mais « Autoriser les scripts utilisateur » "
                      "est désactivé dans ses détails (chrome://extensions) : elle ne peut rien lire.")

    def submit(self, task: dict) -> str:
        with self._cv:
            self._n += 1
            task = {**task, "id": f"t{self._n}"}
            self.waiting.append(task)
            return task["id"]

    def take(self) -> dict | None:
        with self._cv:
            if not self.waiting:
                return None
            task = self.waiting.pop(0)
            self.taken[task["id"]] = time.time()
            return task

    def finish(self, tid: str, answer: str):
        with self._cv:
            self.taken.pop(tid, None)
            self.answers[tid] = answer
            self._cv.notify_all()

    def wait(self, tid: str, pickup: float = 90, timeout: float = 900) -> str | None:
        """The extension's last line for a task; None if it did not take it within `pickup`
        seconds (extension gone: the task is withdrawn) or did not finish within `timeout`."""
        start = time.time()
        with self._cv:
            while tid not in self.answers:
                if any(t["id"] == tid for t in self.waiting):
                    if time.time() - start > pickup:
                        self.waiting = [t for t in self.waiting if t["id"] != tid]
                        return None
                elif time.time() - self.taken.get(tid, start) > timeout:
                    self.taken.pop(tid, None)
                    return "délai dépassé (15 min)"
                self._cv.wait(2)
            return self.answers.pop(tid)


BRIDGE = Bridge()


CHROME_BINARIES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")


_CHROME_EXE = {"chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"}


def chrome_running() -> bool:
    """Is a Chrome/Chromium browser already open? Keys off the executable's own name (not any
    command line that merely mentions "chrome"), and keeps only the main process — renderers and
    helpers carry --type=, so they are skipped."""
    try:
        out = subprocess.run(["pgrep", "-af", "chrom"], capture_output=True, text=True).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        cmd = parts[1]
        exe = cmd.split()[0].rsplit("/", 1)[-1].lower()
        if exe in _CHROME_EXE and "--type=" not in cmd:
            return True
    return False


def _graphical_env() -> dict | None:
    """Env for launching a GUI app. None if no graphical session is reachable (e.g. the server
    runs over SSH or from a non-graphical shell). A browser cannot be opened without one."""
    env = dict(os.environ)
    if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"):
        return env
    # Not in our own environment (server started over SSH, from a service...): the desktop
    # session publishes its variables in the systemd user environment.
    keys = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k in keys and v:
            env[k] = v
    if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"):
        return env
    # Last resort: an X server socket belonging to this user (never the login screen's).
    xdir = Path("/tmp/.X11-unix")
    socks = sorted(s for s in xdir.glob("X*") if s.stat().st_uid == os.getuid()) if xdir.is_dir() else []
    xauth = Path.home() / ".Xauthority"
    if not socks or not xauth.exists():
        return None
    env["DISPLAY"] = ":" + socks[0].name[1:]
    env["XAUTHORITY"] = str(xauth)
    return env


def launch_chrome(binary: str | None = None, wait: float = 8, hidden: bool = False) -> tuple[bool, str]:
    """Opens Chrome if it is closed, so the extension can connect. Returns (running, reason).
    hidden: without any window (--no-startup-window): Chrome stays in the background as long as
    an extension keeps it there (the bcn-pisos one has the "background" permission)."""
    if chrome_running():
        return True, ""
    exe = binary or next((shutil.which(b) for b in CHROME_BINARIES if shutil.which(b)), None)
    if not exe:
        return False, "introuvable"
    env = _graphical_env()
    if env is None:
        return False, "pas d'affichage"
    try:
        subprocess.Popen([exe] + (["--no-startup-window"] if hidden else []), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        return False, "introuvable"
    deadline = time.time() + wait
    while time.time() < deadline:        # let the window and the extension come up
        time.sleep(1)
        if chrome_running():
            break
    time.sleep(2)                        # extension ↔ CLI handshake
    return (True, "") if chrome_running() else (False, "pas d'affichage")


class ChromeImport:
    """Runs the Chrome imports of one search and collects what the server received from them.
    Through the bcn-pisos extension when it is connected (Bridge: fast, several sites at once),
    otherwise through a Claude in Chrome session per site."""

    def __init__(self, cfg: dict, port: int):
        self.cfg = cfg
        self.port = port
        self.received: dict[str, list[dict]] = {}
        self.pending: dict[str, str] = {}       # site -> extension task id
        self._lock = threading.Lock()
        self.blocked: dict[str, datetime] = {}  # site -> when it last asked for a verification
        self.read_at: dict[str, datetime] = {}  # site -> last reading

    def resume(self, name: str):
        """The user passed the site's verification: the veille reads it again."""
        self.blocked.pop(name, None)

    def due(self, name: str) -> bool:
        """May the veille open this site now? Not for `chrome.pause_captcha_minutes` after a
        verification (asking again every 10 minutes only makes the site stricter; full searches
        still try), nor more often than the site's own `veille_minutes`."""
        now = datetime.now()
        pause = float(self._setting("pause_captcha_minutes", "pause_captcha_minutes", 360) or 0)
        if name in self.blocked and now - self.blocked[name] < timedelta(minutes=pause):
            return False
        every = float((self.cfg["sources"].get(name) or {}).get("veille_minutes") or 0)
        return name not in self.read_at or now - self.read_at[name] >= timedelta(minutes=every)

    def handles(self, name: str) -> bool:
        """Is this site of the search read through Chrome?"""
        scfg = self.cfg["sources"].get(name) or {}
        if name not in chrome_sites() or not scfg.get("via_chrome") or not scfg.get("actif", True):
            return False
        if name == "idealista":
            from .sources import idealista
            return not idealista.has_api_keys()
        return True

    def fast(self) -> bool:
        """Is the bcn-pisos extension there to read the sites (and the veille allowed to use it)?"""
        return BRIDGE.ready() and self._setting("extension", "extension", True) is not False

    def wake(self, wait: float = 40, veille: bool = False) -> bool:
        """Before a search: opens Chrome if it is closed (without any window: the extension reads
        in a minimized one) and gives the extension time to ask for work (it asks every 30 s).
        True if it is there. The veille does it only once the extension was seen since the
        server started (it would wait for nothing every 10 minutes otherwise)."""
        if self._setting("extension", "extension", True) is False:
            return False
        if BRIDGE.ready():
            return True
        if veille and not BRIDGE.seen:
            return False
        if not chrome_running():
            if not self._setting("lancer", "lancer_chrome", True):
                return False
            hidden = self._setting("sans_fenetre", "sans_fenetre", True) is not False
            print("    Chrome fermé : ouverture" + (" en arrière-plan, sans fenêtre…" if hidden else "…"))
            ok, _ = launch_chrome(self._setting("binaire", "chrome_binaire", None),
                                  float(self._setting("attente", "attente_chrome", 8)), hidden=hidden)
            if not ok:
                return False
        deadline = time.time() + wait
        while time.time() < deadline and not BRIDGE.ready():
            time.sleep(1)
        return BRIDGE.ready()

    def record(self, res: dict, site: str = "idealista"):
        """Called by the server when the Chrome tab posts its listings."""
        with self._lock:
            self.received.setdefault(site, []).append(res)

    def _store(self) -> Store:
        return Store(resolve(self.cfg, self.cfg["sortie"]["base"]))

    def pending_ids(self, limit: int | None = None) -> list[str]:
        """Idealista ids whose own page was never read (the results page cuts the description)."""
        if limit is None:
            limit = int(self.cfg["sources"]["idealista"].get("fiches_chrome") or 0)
        if limit <= 0:
            return []
        return [sid for _, sid, _ in self._store().missing_details("idealista", limit) if sid.isdigit()]

    def to_verify(self, name: str) -> list[list[str]]:
        """[source_id, url] of listings missing from the latest results pages: the script opens
        their own page to see if they are still online (the results pages read are only the
        first few, so missing from them proves nothing)."""
        n = (self.cfg["sources"].get(name) or {}).get("verifications_chrome")
        if n == 0 or not resolve(self.cfg, self.cfg["sortie"]["base"]).exists():
            return []
        since = (datetime.now() - timedelta(minutes=90)).isoformat(timespec="seconds")
        return [list(x) for x in self._store().to_verify(name, 15 if n is None else int(n), since)]

    def _setting(self, key: str, old: str, default):
        """Chrome settings: section `chrome` (older configs: in sources.idealista)."""
        c = self.cfg.get("chrome") or {}
        if c.get(key) is not None:
            return c[key]
        v = (self.cfg["sources"].get("idealista") or {}).get(old)
        return default if v is None else v

    def script(self, name: str, quick: bool = False) -> tuple[str, str]:
        """(start url, script) of one site; the script that sends the result is poll().
        quick (the veille): first page only, at most 3 new listings opened, no checks."""
        scfg = dict(self.cfg["sources"].get(name) or {})
        cfg = self.cfg
        if quick:
            scfg.update(pages_chrome=1, verifications_chrome=0,
                        fiches_chrome=min(int(scfg.get("fiches_chrome") or 0), 3))
            cfg = {**self.cfg, "sources": {**self.cfg["sources"], name: scfg}}
        if name == "idealista":
            url = search_url(cfg["recherche"], scfg.get("chemin"))
            body, params = IDEALISTA_JS, {"__FICHES__": self.pending_ids(int(scfg.get("fiches_chrome") or 0))}
        else:
            from .sources import SOURCES
            module = SOURCES[name]
            url = module.chrome_url(cfg)
            body, params = module.CHROME_JS, module.chrome_params(cfg, self._store())
        js = (COMMON_JS.replace("__BODY__", body.strip("\n"))
                       .replace("__PAGES__", str(int(scfg.get("pages_chrome") or 3))))
        params = {**params, "__VERIF__": [] if quick else self.to_verify(name)}
        for k, v in params.items():
            js = js.replace(k, json.dumps(v, ensure_ascii=False))
        return url, js

    def poll(self, name: str) -> str:
        return (POLL_JS.replace("__SERVER__", f"http://localhost:{self.port}")
                       .replace("__RECHERCHE__", self._pid())
                       .replace("__SITE__", name))

    def _pid(self) -> str:
        return str(self.cfg.get("_id") or "barcelone")

    def start(self, name: str, quick: bool = False) -> bool:
        """Hands one site to the extension (it reads up to 3 sites at once while the search goes
        on with the others); run() then waits for it. False if the extension is not there."""
        if name in self.pending:
            return True
        if not self.fast() or not self.handles(name):
            return False
        try:
            url, js = self.script(name, quick)
        except Exception:      # e.g. SeLoger place unknown: run() reports it
            return False
        from .sources import LABELS
        self.read_at[name] = datetime.now()
        with self._lock:
            self.received[name] = []
        self.pending[name] = BRIDGE.submit({"site": name, "nom": LABELS.get(name, name), "url": url, "js": js,
                                            "pid": self._pid(),
                                            "premier_plan": bool(self._setting("captcha_premier_plan",
                                                                               "captcha_premier_plan", False)),
                                            "envoi": f"/{self._pid()}/api/import/{name}"})
        return True

    def prefetch(self, names, quick: bool = False):
        for name in names:
            self.start(name, quick)

    def run(self, name: str = "idealista", quick: bool = False) -> dict:
        from .sources import LABELS
        label = LABELS.get(name, name)
        if name in self.pending or self.start(name, quick):
            answer = BRIDGE.wait(self.pending.pop(name))
            if answer is not None:
                time.sleep(1)
                return self._outcome(name, answer, extension=True)
            if quick:
                return {"statut": "erreur", "trouvees": 0, "gardees": 0, "message": "extension Chrome absente"}
            print("    l'extension Chrome n'a pas pris la tâche : lecture via Claude in Chrome")
        elif quick:
            return {"statut": "erreur", "trouvees": 0, "gardees": 0, "message": "extension Chrome absente"}
        return self._run_claude(name, label)

    def _run_claude(self, name: str, label: str) -> dict:
        exe = shutil.which("claude")
        if not exe:
            return {"statut": "erreur", "message": "commande « claude » introuvable", "trouvees": 0, "gardees": 0}
        if self._setting("lancer", "lancer_chrome", True) and not chrome_running():
            print("    Chrome fermé : ouverture…")
            ok, reason = launch_chrome(self._setting("binaire", "chrome_binaire", None),
                                       float(self._setting("attente", "attente_chrome", 8)))
            if not ok:
                msg = ("Google Chrome est introuvable : installez-le, ou indiquez son chemin dans "
                       "chrome.binaire (config.yaml)." if reason == "introuvable" else
                       "Chrome n'a pas pu être ouvert : aucune session graphique accessible. Lancez le "
                       "serveur depuis votre bureau (une session de l'écran), ou ouvrez Chrome vous-même "
                       "avant la recherche.")
                return {"statut": "erreur", "trouvees": 0, "gardees": 0, "message": msg}
        try:
            url, js = self.script(name)
        except Exception as exc:        # e.g. SeLoger place unknown
            return {"statut": "non configuré", "trouvees": 0, "gardees": 0, "message": str(exc)}
        prompt = PROMPT.format(url=url, js=js, poll=self.poll(name))
        with self._lock:
            self.received[name] = []
        print(f"    Chrome : ouverture de {label} ({datetime.now():%H:%M})…")
        try:
            proc = subprocess.run(
                [exe, "-p", "--chrome", "--model", str(self._setting("modele", "modele_chrome", "haiku")),
                 "--allowedTools", *TOOLS, "--", prompt],
                capture_output=True, text=True, timeout=900)
            answer = ((proc.stdout or "").strip().splitlines()[-1:] or [""])[0]
        except subprocess.TimeoutExpired:
            answer = "délai dépassé (15 min)"
        time.sleep(3)   # the form may reach the server just after the session ends
        return self._outcome(name, answer)

    def _outcome(self, name: str, answer: str, extension: bool = False) -> dict:
        from .sources import LABELS
        label = LABELS.get(name, name)
        if re.search(r'"blocage":\s*true', answer):
            self.blocked[name] = datetime.now()
        elif re.search(r'"annonces":\s*[1-9]', answer):
            self.resume(name)
        with self._lock:
            got = list(self.received.get(name) or [])
        if got:
            total = {k: sum(r.get(k, 0) for r in got)
                     for k in ("trouvees", "gardees", "nouvelles", "prix_modifies", "retirees", "fiches",
                               "verifiees", "disparues")}
            if re.search(r'"blocage":\s*true', answer):     # stopped by a verification after a few pages
                print(f"    ⚠ {label} a affiché une vérification en cours de lecture : ouvrez {label} dans "
                      "Chrome et passez-la vous-même")
                return {"statut": "ok", "message": f"via Chrome, lecture partielle : {label} demande une "
                        "vérification (ouvrez le site dans Chrome et passez-la)", **total}
            return {"statut": "ok", "message": "via Chrome", **total}
        if "blocage" in answer and "true" in answer:
            return {"statut": "bloqué", "trouvees": 0, "gardees": 0,
                    "message": f"{label} a affiché une vérification : ouvrez {label} dans Chrome, "
                               "passez-la vous-même, puis relancez la recherche"}
        if '"annonces": 0' in answer or '"annonces":0' in answer:
            return {"statut": "vide", "trouvees": 0, "gardees": 0,
                    "message": f"{label} ouvert dans Chrome, mais aucune annonce lue : la page a peut-être changé"}
        if extension:
            return {"statut": "erreur", "trouvees": 0, "gardees": 0,
                    "message": "lecture par l'extension Chrome interrompue : " + answer[:160]}
        return {"statut": "erreur", "trouvees": 0, "gardees": 0,
                "message": "pas de réponse de Chrome : Chrome est ouvert, mais l'extension Claude in Chrome "
                           "n'a pas répondu. Vérifiez qu'elle est installée et connectée à votre compte "
                           "(une seule fois), puis relancez. " + answer[:160]}
