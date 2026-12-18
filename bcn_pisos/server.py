"""Serves the dashboard on the local network: python -m bcn_pisos serveur

One dashboard per search (config `recherches`), under its id:
GET  /                       the first search's dashboard (/barcelone/, /montpellier/...)
GET  /<id>/                  that search's dashboard
GET  /<id>/api/etat          whether a search is running, when the last one ran, when the next one runs
POST /<id>/api/recherche     starts that search in the background (searches run one at a time)
GET  /<id>/idealista         the "Envoyer à bcn-pisos" bookmarklet and a paste box
POST /<id>/api/import/<site> listings read in the user's browser (Idealista, SeLoger, Leboncoin)
GET  /api/chrome/tache       the bcn-pisos Chrome extension asks for a site to read (chrome.Bridge)
POST /api/chrome/fin         … and gives its last line
POST /api/chrome/debloque    … a verification page it left open was passed: searches again
GET  /api/recherches         every search with its state (for the Android app)
POST /api/recherche?toutes=1 starts every search
GET  /api/evenements?depuis=N  events newer than N (notifications.py); /api/flux: the same, live (SSE)
POST /api/evenements/test    a test notification
GET  /api/ecran              whether this computer's screen is locked, and the captchas waiting
POST /api/ecran              {action: deverrouiller|verrouiller}: from a Tailscale device only (ecran.py)
GET  /app/                   the Android app (android/), to install on the phone
The addresses without /<id>/ (old bookmarks, the bookmarklet) go to the first search.

All searches also run on their own every `serveur.recherche_auto_heures` hours, and in between
the veille looks at the first page of the sites read directly every `serveur.veille_minutes`.
There is no password: anyone on the same network can open the page and start a search.
"""
from __future__ import annotations

import copy
import html as htmlmod
import json
import re
import socket
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from .config import resolve
from .store import Store


def lan_addresses() -> list[str]:
    """IPv4 addresses other devices can use to reach this machine."""
    addrs = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # no packet is sent: this only picks the outgoing interface
            addrs.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in addrs and not ip.startswith("127.") and not ip.startswith("172.17."):
                addrs.append(ip)
    except OSError:
        pass
    return addrs or ["127.0.0.1"]


class SearchRunner:
    """Runs the searches one at a time (they share Chrome and the network), in a queue."""

    def __init__(self, searches: dict[str, dict], run_search, build_dashboard, chromes=None, run_ia=None,
                 events=None):
        self.searches = searches
        self.events = events
        self.chromes = chromes or {}
        self._run_ia = run_ia
        self._run_search = run_search
        self._build = build_dashboard
        self.lock = threading.Lock()
        self.queue: list[str] = []
        self.current: str | None = None
        self.phase = ""
        self.started_at: str | None = None
        self.errors: dict[str, str] = {}
        first = next(iter(searches.values()))
        hours = float(first["serveur"].get("recherche_auto_heures") or 0)
        self.interval = timedelta(hours=hours) if hours > 0 else None
        self.next_auto: datetime | None = None
        minutes = float(first["serveur"].get("veille_minutes") or 0)
        self.watch_every = timedelta(minutes=max(minutes, 2)) if minutes > 0 else None
        self.next_watch = datetime.now() + self.watch_every if self.watch_every else None
        self.watching = False
        self.updated: dict[str, str] = {}     # when the veille last changed a search's listings
        self.checks_told: dict[tuple, datetime] = {}   # (search, site) -> last captcha alert
        self.passed_at: dict[str, datetime] = {}       # search -> last search started by a passed captcha
        self.complete: set[str] = set()                # searches queued with a check of every listing
        # every N hours an automatic search is a complete check: each listing the sites no longer
        # show is opened, so the let ones leave the base (0 = never)
        self.complete_every = float(first["serveur"].get("verification_complete_heures", 24) or 0)

    @property
    def running(self) -> bool:
        return self.current is not None

    def start(self, pids: list[str] | None = None, complete: bool = False) -> bool:
        """Queues searches (default: all); False if they were all already running or queued.
        complete: each site also opens the page of every listing it did not show, to withdraw
        those no longer online (instead of 15 per site and per search)."""
        added = False
        with self.lock:
            if complete:
                self.complete.update(p for p in (pids or list(self.searches)) if p in self.searches)
            for pid in pids or list(self.searches):
                if pid in self.searches and pid != self.current and pid not in self.queue:
                    self.queue.append(pid)
                    added = True
            self._launch()
        return added

    def _launch(self):
        """Starts the worker if searches wait (called with the lock held)."""
        if self.current is None and self.queue and not self.watching:
            self.current = self.queue[0]       # reserved now: the worker thread takes it
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.current = None
                    break
                pid = self.current = self.queue.pop(0)
                self.started_at = datetime.now().isoformat(timespec="seconds")
            cfg = self.searches[pid]
            error = ""
            try:
                self.phase = "recherche"
                run_cfg = copy.deepcopy(cfg)
                if pid in self.complete:
                    self.complete.discard(pid)
                    for scfg in run_cfg["sources"].values():
                        scfg.update(verifications=1000,
                                    verifications_chrome=int(scfg.get("verifications_completes") or 150))
                    print(f"\n(vérification complète : toutes les annonces de {cfg['ville']['nom']} sont contrôlées)")
                    self._store(cfg).set_meta("verification_complete", self.started_at)
                chrome = self.chromes.get(pid)
                saved = chrome.cfg if chrome is not None else None
                if chrome is not None:
                    chrome.cfg = run_cfg         # its checks follow this run's settings
                try:
                    report = self._run_search(run_cfg, None, None, None, False, chrome=chrome)
                finally:
                    if chrome is not None:
                        chrome.cfg = saved
                self.alert_checks(pid, cfg, report)
                self._build(cfg)
                if self._run_ia:
                    self.phase = "ia"
                    self._run_ia(cfg)
                    self._build(cfg)
                self.errors[pid] = ""
            except Exception as exc:  # the server must survive a failed search
                self.errors[pid] = error = f"{exc.__class__.__name__}: {exc}"
                traceback.print_exc()
            finally:
                self.phase = ""
            if self.events is not None:
                try:
                    from .notifications import collect
                    collect(cfg, self.events, error)
                except Exception:   # notifications must never stop the searches
                    traceback.print_exc()
        if self.interval:
            self.next_auto = datetime.now() + self.interval

    @staticmethod
    def _store(cfg: dict) -> Store:
        return Store(resolve(cfg, cfg["sortie"]["base"]))

    def complete_due(self) -> list[str]:
        """Searches whose last complete check is older than `verification_complete_heures`."""
        if not self.complete_every:
            return []
        limit = (datetime.now() - timedelta(hours=self.complete_every)).isoformat(timespec="seconds")
        return [pid for pid, cfg in self.searches.items()
                if (self._store(cfg).get_meta("verification_complete") or "") < limit]

    def scheduler(self):
        while True:
            time.sleep(30)
            if self.next_auto and datetime.now() >= self.next_auto:
                self.next_auto = None
                due = self.complete_due()
                if due:
                    self.start(due, complete=True)
                self.start()
            if self.next_watch and datetime.now() >= self.next_watch:
                try:
                    self.watch()
                finally:
                    self.next_watch = datetime.now() + self.watch_every

    def watch(self):
        """The veille: a quick look at the first page of the sites read directly (no Chrome),
        between two searches, so a new listing is announced within minutes."""
        with self.lock:
            if self.current is not None or self.queue:
                return                            # a full search is on: it does better
            self.watching = True
        try:
            for pid, cfg in self.searches.items():
                try:
                    report = self._run_search(copy.deepcopy(cfg), None, None, None, False, veille=True,
                                              chrome=self.chromes.get(pid))
                except Exception:
                    traceback.print_exc()
                    continue
                self.alert_checks(pid, cfg, report)
                src = (report or {}).get("sources") or {}
                new = sum(e.get("nouvelles", 0) for e in src.values())
                changed = new + sum(e.get("prix_modifies", 0) for e in src.values())
                if not changed:
                    continue
                self.updated[pid] = datetime.now().isoformat(timespec="seconds")
                try:
                    if new and self._run_ia:
                        self._run_ia(cfg)         # scores the new ones only
                    self._build(cfg)
                except Exception:
                    traceback.print_exc()
                if self.events is not None:
                    try:
                        from .notifications import collect
                        collect(cfg, self.events, resume=False)
                    except Exception:
                        traceback.print_exc()
        finally:
            with self.lock:
                self.watching = False
                self._launch()

    def alert_checks(self, pid: str, cfg: dict, report: dict | None):
        """A site read in Chrome asked for a verification (captcha): tells the phone, at most once
        every 3 hours per site. Only the user can pass it, in Chrome on this computer, where the
        extension leaves its page open."""
        if self.events is None:
            return
        from .sources import LABELS
        now = datetime.now()
        for name, e in ((report or {}).get("sources") or {}).items():
            asked = "vérification" in (e.get("message") or "") and (e.get("statut") == "bloqué" or "partielle" in e.get("message", ""))
            key = (pid, name)
            if not asked:
                if e.get("statut") == "ok":
                    self.checks_told.pop(key, None)
                continue
            if key in self.checks_told and now - self.checks_told[key] < timedelta(hours=3):
                continue
            self.checks_told[key] = now
            label, ville = LABELS.get(name, name), cfg["ville"]["nom"]
            try:
                self.events.add("verification", recherche=pid, ville=ville,
                                titre=f"{label} demande une vérification",
                                sous_titre=f"{ville} : lecture {'partielle' if e.get('statut') == 'ok' else 'impossible'}",
                                texte=(f"{label} affiche un captcha dans la fenêtre réduite de Chrome, sur "
                                       "l'ordinateur : passez-le là ou depuis le téléphone (bouton 🖥 "
                                       "de l'appli pour déverrouiller l'écran, puis bureau à distance). "
                                       "La recherche se relance d'elle-même ensuite."),
                                page=f"/{pid}/")
                print(f"  Notification : {label} demande une vérification.")
            except Exception:      # notifications must never stop the searches
                traceback.print_exc()

    def check_passed(self, pid: str, site: str) -> bool:
        """The user passed a verification the extension had left open: the search runs again (at
        most once every 10 minutes, so that a site asking again does not start a loop)."""
        if pid not in self.searches:
            return False
        from .sources import LABELS
        self.checks_told.pop((pid, site), None)
        if self.chromes.get(pid) is not None:
            self.chromes[pid].resume(site)
        now = datetime.now()
        if pid in self.passed_at and now - self.passed_at[pid] < timedelta(minutes=10):
            return False
        self.passed_at[pid] = now
        print(f"  {LABELS.get(site, site)} : vérification passée, nouvelle recherche "
              f"{self.searches[pid]['ville']['nom']}.")
        return self.start([pid])

    def state(self, pid: str) -> dict:
        cfg = self.searches[pid]
        last = Store(resolve(cfg, cfg["sortie"]["base"])).last_run()
        mine = self.current == pid
        return {
            "en_cours": mine,
            "en_attente": pid in self.queue,
            "autre": self.searches[self.current]["ville"]["nom"] if self.current and not mine else None,
            "phase": self.phase if mine else "",
            "debut": self.started_at if mine else None,
            "derniere": last and {"debut": last.get("started"), "fin": last.get("finished")},
            "prochaine_auto": self.next_auto.isoformat(timespec="seconds") if self.next_auto else None,
            "maj": self.updated.get(pid),         # the veille found something after the last search
            "erreur": self.errors.get(pid, ""),
        }


MAX_UPLOAD = 30 * 1024 * 1024
APK = Path(__file__).resolve().parent.parent / "android" / "build" / "bcn-pisos.apk"

# Runs on the Idealista page, in the user's own browser (which has passed the site's checks):
# it sends a copy of the page, without scripts and styles, to this server in a new tab. If the
# site's security policy forbids that, it copies the page and opens the paste box instead.
_BOOKMARKLET = """(function(){var H='__HOST__';
if(!/(^|\\.)idealista\\.com$/.test(location.hostname)){alert("Ouvrez d'abord une page de résultats Idealista.");return;}
var d=document.documentElement.cloneNode(true);
d.querySelectorAll('script,style,svg,noscript,iframe,link,template').forEach(function(e){e.remove();});
var h=d.outerHTML,done=false;
document.addEventListener('securitypolicyviolation',function(e){if(done||String(e.violatedDirective).indexOf('form-action')!==0)return;done=true;
navigator.clipboard.writeText(h).then(function(){window.open(H+'/idealista?coller=1','_blank');},function(){alert('Envoi bloqué par le site : enregistrez la page avec Ctrl+S.');});});
var f=document.createElement('form');f.method='POST';f.action=H+'/api/import/idealista';f.target='_blank';f.acceptCharset='utf-8';f.style.display='none';
var t=document.createElement('textarea');t.name='html';t.value=h;f.appendChild(t);document.body.appendChild(f);f.submit();
setTimeout(function(){f.remove();},2000);})();"""

_PAGE = """<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>__TITLE__ · bcn-pisos</title>
<style>body{font:15px/1.5 system-ui,sans-serif;max-width:720px;margin:32px auto;padding:0 18px;color:#1d1d1b;background:#f6f5f2}
@media (prefers-color-scheme:dark){body{background:#151514;color:#eceae4}textarea{background:#1f1f1d;color:inherit}}
h1{font-size:22px}a.bm{display:inline-block;padding:10px 16px;border-radius:8px;background:#c2410c;color:#fff;
font-weight:600;text-decoration:none;cursor:grab}button{padding:8px 16px;border-radius:8px;border:0;background:#c2410c;
color:#fff;font-weight:600;cursor:pointer}textarea{width:100%;height:140px;font:12px monospace}
.ok{background:#e8f6ec;color:#15803d;padding:12px 16px;border-radius:10px;font-weight:600}
.warn{background:#fdf3e2;color:#b45309;padding:12px 16px;border-radius:10px}small{color:#6b6a66}</style></head>
<body>__BODY__</body></html>"""


_GZ: dict = {}


def _gzip(body: bytes) -> bytes:
    """Compressed once per content (the pages change only after a search)."""
    import gzip
    import hashlib
    key = hashlib.sha1(body).digest()
    if key not in _GZ:
        if len(_GZ) > 20:
            _GZ.clear()
        _GZ[key] = gzip.compress(body, 6)
    return _GZ[key]


def _page(title: str, body: str) -> bytes:
    return _PAGE.replace("__TITLE__", htmlmod.escape(title)).replace("__BODY__", body).encode()


def idealista_help_page(host: str, paste: bool, pid: str = "barcelone") -> bytes:
    code = "javascript:" + _BOOKMARKLET.replace("__HOST__", f"http://{host}/{pid}").replace("\n", "")
    note = ('<p class="warn">Idealista a refusé l\'envoi direct : la page a été <b>copiée</b>. '
            'Collez-la ci-dessous (Ctrl+V) puis cliquez sur « Importer ».</p>') if paste else ""
    body = f"""<h1>Ajouter les annonces Idealista</h1>{note}
<p>Idealista bloque les programmes, mais pas votre navigateur. Ce bouton envoie à bcn-pisos
les annonces de la page Idealista que vous regardez.</p>
<h3>1. Une seule fois : installer le bouton</h3>
<p>Faites glisser ce bouton dans la barre de favoris de votre navigateur
(Ctrl+Maj+B pour l'afficher) :</p>
<p><a class="bm" href="{htmlmod.escape(code, quote=True)}" onclick="alert('Faites-le glisser dans la barre de favoris.');return false;">Envoyer à bcn-pisos</a></p>
<h3>2. À chaque fois</h3>
<p>Sur idealista.com, affichez une page de résultats (location à Barcelone, avec vos filtres),
puis cliquez sur le favori « Envoyer à bcn-pisos ». Un onglet indique combien d'annonces ont été
ajoutées. Passez à la page suivante et recommencez si vous voulez.</p>
<p><small>Le navigateur peut avertir que le formulaire « n'est pas sécurisé » (le serveur est en
http sur votre réseau local) : choisissez « Envoyer quand même ».
Une annonce disparaît du tableau si elle n'a pas été revue pendant 7 jours.</small></p>
<h3>Autre méthode : coller la page</h3>
<form method="post" action="/{pid}/api/import/idealista">
<textarea name="html" placeholder="Collez ici le code de la page (Ctrl+U sur Idealista, Ctrl+A, Ctrl+C)" {"autofocus" if paste else ""}></textarea>
<p><button>Importer</button> &nbsp; <a href="/{pid}/">Retour au tableau de bord</a></p></form>"""
    return _page("Idealista", body)


def import_result_page(res: dict, site: str = "Idealista", pid: str = "barcelone") -> bytes:
    if not res["trouvees"]:
        body = ('<h1>Aucune annonce trouvée</h1><p class="warn">Cette page ne contient pas de liste '
                'd\'annonces. Ouvrez une <b>page de résultats</b> Idealista (pas une fiche '
                'd\'annonce) puis recliquez sur le favori.</p><p>Si c\'était bien une page de '
                'résultats, le format du site a peut-être changé : enregistrez-la (Ctrl+S) et '
                'gardez-la pour le diagnostic.</p><p><a href="/' + pid + '/">Retour au tableau de bord</a></p>')
        return _page(site, body)
    ecart = ", ".join(f"{v} {k}" for k, v in res["ecartees"].items())
    body = (f'<h1>{htmlmod.escape(site)}</h1><p class="ok">✓ {res["trouvees"]} annonces lues, {res["gardees"]} '
            f'gardées : {res["nouvelles"]} nouvelles, {res["prix_modifies"]} prix modifiés.</p>'
            + (f"<p><small>Écartées : {htmlmod.escape(ecart)}</small></p>" if ecart else "")
            + f'<p><a href="/{pid}/">Ouvrir le tableau de bord</a> · vous pouvez fermer cet onglet et '
              'envoyer la page de résultats suivante.</p>')
    return _page(site, body)


def make_handler(searches: dict[str, dict], runner: SearchRunner, build_dashboard, others=None):
    first = next(iter(searches))
    idealista_pid = next((k for k, v in searches.items() if (v["sources"].get("idealista") or {}).get("actif", True)
                          and v["ville"].get("pays") == "es"), first)
    from .chrome import chrome_sites
    import_sites = chrome_sites()

    def build(cfg):
        return build_dashboard(cfg, others=others)

    class Handler(BaseHTTPRequestHandler):
        server_version = "bcn-pisos"

        def _send(self, code: int, body: bytes, ctype: str):
            # pages and data compressed (1.4 MB → ~300 KB): the phone loads them over Tailscale
            if len(body) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or "") \
                    and ctype.startswith(("text/", "application/json")):
                body = _gzip(body)
                gz = True
            else:
                gz = False
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass     # the Chrome tab closed before the answer: what it sent is already saved

        def _json(self, code: int, data: dict):
            self._send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _cors(self):
            # Lets an Idealista page open in the user's Chrome post its listings to this
            # server (Chrome also asks the page for "local network" permission).
            origin = self.headers.get("Origin") or ""
            if re.fullmatch(r"https://([a-z0-9-]+\.)*(idealista\.com|seloger\.com|leboncoin\.fr)", origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")

        def end_headers(self):
            if "/api/" in self.path:
                self._cors()
            super().end_headers()

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _route(self) -> tuple[str | None, str]:
            """("montpellier", "/api/etat") for /montpellier/api/etat; the first search when the
            address has no search id; (None, "") for an unknown id."""
            path = self.path.split("?")[0]
            parts = path.strip("/").split("/", 1)
            if parts[0] in searches:
                return parts[0], "/" + (parts[1] if len(parts) > 1 else "")
            if path.startswith("/api/import/idealista") or path == "/idealista":
                return idealista_pid, path
            return first, path

        def _query(self) -> dict:
            return {k: v[-1] for k, v in parse_qs(self.path.split("?", 1)[1]).items()} if "?" in self.path else {}

        def _after(self) -> int:
            try:
                return int(self._query().get("depuis", "-1"))
            except ValueError:
                return -1

        def _stream(self):
            """Server-sent events: the app keeps this open and gets each event at once."""
            log = runner.events
            after = self._after()
            if after < 0:
                after = log.last_id
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(f"event: bonjour\ndata: {json.dumps({'dernier': log.last_id})}\n\n".encode())
                self.wfile.flush()
                while True:
                    evs = log.wait(after, timeout=25)[-30:]   # after days offline: only the latest
                    for ev in evs:
                        self.wfile.write(f"id: {ev['id']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                        after = ev["id"]
                    if not evs:
                        self.wfile.write(b": ping\n\n")   # keeps phones and routers from closing it
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def _app_page(self):
            apk = APK.exists()
            when = datetime.fromtimestamp(APK.stat().st_mtime).strftime("%d/%m/%Y %H:%M") if apk else ""
            body = ("<h1>Application Android</h1>"
                    + (f'<p><a class="bm" href="/app/bcn-pisos.apk">Télécharger bcn-pisos.apk</a> '
                       f'<small>({APK.stat().st_size // 1024} Ko, {when})</small></p>'
                       "<ol><li>Ouvrez cette page <b>sur le téléphone</b> (Tailscale activé) et touchez le bouton.</li>"
                       "<li>Ouvrez le fichier téléchargé ; Android demande d'autoriser l'installation depuis "
                       "Chrome (« sources inconnues ») : acceptez pour cette fois.</li>"
                       "<li>Dans l'app, autorisez les notifications et laissez-la fonctionner en arrière-plan "
                       "(pas d'optimisation de batterie) : c'est ce qui permet les alertes en temps réel.</li></ol>"
                       if apk else "<p class='warn'>L'application n'est pas encore construite "
                                   "(<code>android/construire.sh</code>).</p>"))
            self._send(200, _page("Application Android", body), "text/html; charset=utf-8")

        def do_GET(self):
            raw = self.path.split("?")[0]
            if raw == "/api/flux" and runner.events is not None:
                return self._stream()
            if raw == "/api/evenements" and runner.events is not None:
                after = self._after()
                return self._json(200, {"dernier": runner.events.last_id,
                                        "evenements": runner.events.since(after)[-100:]})
            if raw == "/api/chrome/tache":
                return self._chrome_task()
            if raw == "/api/notifications":            # every city's notification filters
                return self._json(200, {"villes": [self._notif_state(k, v) for k, v in searches.items()]})
            if raw == "/api/recherches":
                return self._json(200, {"recherches": [{"id": k, "nom": v["ville"]["nom"], **runner.state(k)}
                                                       for k, v in searches.items()]})
            if raw == "/api/ecran":
                return self._screen()
            if raw in ("/app", "/app/"):
                return self._app_page()
            if raw == "/app/bcn-pisos.apk" and APK.exists():
                body = APK.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.android.package-archive")
                self.send_header("Content-Disposition", 'attachment; filename="bcn-pisos.apk"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            pid, path = self._route()
            qs_part = "?" + self.path.split("?", 1)[1] if "?" in self.path else ""   # e.g. ?appli=1
            if raw.strip("/") in searches and not raw.endswith("/"):
                self.send_response(301)                 # relative links need the final slash
                self.send_header("Location", raw + "/" + qs_part)
                self.send_header("Content-Length", "0")
                return self.end_headers()
            cfg = searches[pid]
            if path in ("/", "/index.html"):
                if raw in ("/", "/index.html") and len(searches) > 1:
                    self.send_response(302)
                    self.send_header("Location", f"/{first}/" + qs_part)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                page = resolve(cfg, cfg["sortie"]["tableau"])
                if not page.exists():
                    build(cfg)
                self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/etat":
                self._json(200, runner.state(pid))
            elif path == "/api/notifications":
                self._json(200, self._notif_state(pid, cfg))
            elif path == "/api/perso":                 # favourites and hidden, shared by the PC and the phone
                self._json(200, Store(resolve(cfg, cfg["sortie"]["base"])).get_meta("perso") or {})
            elif path == "/api/ligne":                 # one line's route, for the map (bus lines: on demand)
                from urllib.parse import parse_qs as qs
                from .transports import line_traces, network
                lid = (qs(self.path.split("?", 1)[1]).get("id") or [""])[0] if "?" in self.path else ""
                traces = line_traces(network(cfg, log=lambda *a: None, fetch=False), lid)
                self._json(200 if traces else 404, {"id": lid, "traces": traces})
            elif path == "/idealista":
                host = self.headers.get("Host") or f"localhost:{self.server.server_address[1]}"
                self._send(200, idealista_help_page(host, "coller=1" in self.path, pid),
                           "text/html; charset=utf-8")
            else:
                self._send(404, b"Page introuvable", "text/plain; charset=utf-8")

        def do_POST(self):
            raw = self.path.split("?")[0]
            if raw == "/api/evenements/test" and runner.events is not None:
                ev = runner.events.add("test", titre="bcn-pisos", texte="Les notifications fonctionnent.",
                                       page=f"/{first}/")
                return self._json(200, ev)
            if raw == "/api/ecran":
                return self._screen(post=True)
            if raw == "/api/chrome/fin":
                return self._chrome_done()
            if raw == "/api/chrome/debloque":
                return self._chrome_passed()
            if raw == "/api/recherche" and self._query().get("toutes"):
                runner.start(complete=bool(self._query().get("complet")))
                return self._json(202, {"recherches": [{"id": k, **runner.state(k)} for k in searches]})
            pid, path = self._route()
            cfg = searches[pid]
            if path == "/api/import/idealista/json":
                return self._import_idealista_json(cfg)
            if path == "/api/import/idealista":
                return self._import_idealista(cfg, pid)
            m = re.fullmatch(r"/api/import/([a-z]+)", path)
            if m and m.group(1) in import_sites:
                return self._import_site(cfg, pid, m.group(1))
            if path == "/api/notifications":
                data = self._body_json()
                if data is None:
                    return self._json(400, {"erreur": "JSON attendu"})
                store = Store(resolve(cfg, cfg["sortie"]["base"]))
                if data.get("filtres") is None:
                    store.set_meta("filtres_notif", None)
                else:
                    f = dict(data["filtres"])
                    f["enregistre"] = datetime.now().isoformat(timespec="seconds")
                    store.set_meta("filtres_notif", f)
                return self._json(200, self._notif_state(pid, cfg))
            if path == "/api/perso":
                data = self._body_json()
                if not isinstance(data, dict):
                    return self._json(400, {"erreur": "JSON attendu"})
                perso = {k: sorted({str(x) for x in data.get(k) or []})[:5000] for k in ("favs", "hidden")}
                perso["maj"] = datetime.now().isoformat(timespec="seconds")
                Store(resolve(cfg, cfg["sortie"]["base"])).set_meta("perso", perso)
                return self._json(200, perso)
            if path == "/api/recherche":
                runner.start([pid], complete=bool(self._query().get("complet")))
                self._json(202, runner.state(pid))
            else:
                self._send(404, b"Page introuvable", "text/plain; charset=utf-8")

        def _chrome_task(self):
            """The bcn-pisos extension asks for a site to read (chrome.Bridge)."""
            from .chrome import BRIDGE, extension_version
            if not self._local():
                return self._send(403, b"Interdit", "text/plain; charset=utf-8")
            BRIDGE.hello(self._query().get("scripts") != "0", self._query().get("version"))
            task = BRIDGE.take() if BRIDGE.scripts else None
            if task is None:
                # the version on disk: an extension still running an older one reloads itself
                self.send_response(204)
                self.send_header("X-Extension-Version", extension_version())
                self.end_headers()
                return None
            print(f"  Extension Chrome : lecture de {task['nom']}…")
            self._json(200, task)

        def _chrome_done(self):
            from .chrome import BRIDGE
            if not self._local():
                return self._send(403, b"Interdit", "text/plain; charset=utf-8")
            size = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(size)) if 0 < size < 100_000 else {}
            except ValueError:
                data = {}
            if data.get("id"):
                BRIDGE.finish(str(data["id"]), str(data.get("reponse") or ""))
            self._send(204, b"", "text/plain")

        def _chrome_passed(self):
            if not self._local():
                return self._send(403, b"Interdit", "text/plain; charset=utf-8")
            size = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(size)) if 0 < size < 10_000 else {}
            except ValueError:
                data = {}
            runner.check_passed(str(data.get("recherche") or ""), str(data.get("site") or ""))
            self._send(204, b"", "text/plain")

        def _screen(self, post: bool = False):
            """The phone unlocks the screen to pass a captcha over remote desktop (ecran.py)."""
            from . import ecran
            from .sources import LABELS
            ok = ecran.allowed(self.client_address[0])
            if post:
                data = self._body_json()
                # the custom header makes a browser ask first (CORS), so another site cannot post it
                origin = (self.headers.get("Origin") or "").split("://")[-1]
                if not ok or self.headers.get("X-Bcn-Pisos") != "1" or not isinstance(data, dict) \
                        or (origin and origin != self.headers.get("Host")):
                    return self._json(403, {"erreur": "Réservé aux appareils de votre réseau Tailscale."})
                st = ecran.act(str(data.get("action") or ""))
                print(f"  Écran : {data.get('action')} demandé par {self.client_address[0]} "
                      f"({'fait' if st['ok'] else 'échec'}).")
                return self._json(200 if st["ok"] else 500, st)
            waiting = [{"recherche": pid, "ville": searches[pid]["ville"]["nom"], "site": LABELS.get(site, site),
                        "depuis": when.isoformat(timespec="seconds")}
                       for (pid, site), when in list(runner.checks_told.items()) if pid in searches]
            self._json(200, {"autorise": ok, "verifications": waiting, **(ecran.state() if ok else {})})

        def _local(self) -> bool:
            """The extension runs in this computer's Chrome: tasks are not given to the network."""
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _body_json(self):
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= 1_000_000:
                return None
            try:
                return json.loads(self.rfile.read(size).decode("utf-8"))
            except ValueError:
                return None

        def _notif_state(self, pid: str, cfg: dict) -> dict:
            from .notifications import describe, settings
            f = Store(resolve(cfg, cfg["sortie"]["base"])).get_meta("filtres_notif")
            s = settings(cfg)
            return {"id": pid, "nom": cfg["ville"]["nom"], "filtres": f,
                    "actif": bool(s["actif"]) and (f or {}).get("actif", True),
                    "resume": "aucune notification" if f and not f.get("actif", True) else describe(f, s)}

        def _form(self) -> dict | None:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_UPLOAD:
                return None
            return parse_qs(self.rfile.read(size).decode("utf-8", errors="replace"))

        def _checks(self, cfg: dict, site: str, form: dict) -> tuple[int, int]:
            """Own pages of listings missing from the results, opened in Chrome (chrome.py):
            {source_id: 1 still online / 0 gone}. Returns (checked, withdrawn)."""
            try:
                verif = json.loads((form.get("verif") or ["{}"])[0])
            except ValueError:
                return 0, 0
            if not isinstance(verif, dict) or not verif:
                return 0, 0
            online, gone = Store(resolve(cfg, cfg["sortie"]["base"])).apply_checks(
                site, {str(k): bool(v) for k, v in verif.items()})
            print(f"  {site} : {online + gone} annonces vérifiées sur leur page, {gone} retirées (plus en ligne)")
            return online + gone, gone

        def _import_site(self, cfg: dict, pid: str, site: str):
            """Listings read in Chrome on SeLoger, Leboncoin, PAP… (see chrome.py)."""
            from .sources import LABELS, SOURCES
            form = self._form()
            if form is None:
                return self._send(413, b"Page trop grande ou vide", "text/plain; charset=utf-8")
            try:
                rows = json.loads((form.get("annonces") or ["[]"])[0])
                fiches = json.loads((form.get("fiches") or ["{}"])[0])
            except ValueError:
                return self._send(400, b"Donnees illisibles", "text/plain; charset=utf-8")
            checked, gone = self._checks(cfg, site, form)
            res = SOURCES[site].import_payload(cfg, rows if isinstance(rows, list) else [],
                                               fiches if isinstance(fiches, dict) else {})
            res.update(verifiees=checked, disparues=gone)
            chrome = runner.chromes.get(pid)
            if (form.get("origine") or [""])[0] == "chrome" and chrome:
                chrome.record(res, site)
            print(f"  {LABELS[site]} (Chrome) : {res['trouvees']} lues, {res['gardees']} gardées, "
                  f"{res['nouvelles']} nouvelles" + (f", {res['fiches']} descriptions complètes" if res.get("fiches") else ""))
            if res["trouvees"] or gone:
                build(cfg)
            self._send(200, import_result_page(res, LABELS[site], pid), "text/html; charset=utf-8")

        def _import_idealista(self, cfg: dict, pid: str):
            from .sources import idealista
            form = self._form()
            if form is None:
                return self._send(413, b"Page trop grande ou vide", "text/plain; charset=utf-8")
            checked, gone = self._checks(cfg, "idealista", form)
            res = idealista.import_page(cfg, (form.get("html") or [""])[0])
            res.update(verifiees=checked, disparues=gone)
            try:
                res["fiches"] = idealista.import_details(cfg, json.loads((form.get("fiches") or ["{}"])[0]))
            except (ValueError, AttributeError):
                res["fiches"] = 0
            if res["fiches"]:
                print(f"  Idealista : {res['fiches']} descriptions complètes lues")
            chrome = runner.chromes.get(pid)
            if (form.get("origine") or [""])[0] == "chrome" and chrome:
                chrome.record(res, "idealista")
            print(f"  Idealista (navigateur) : {res['trouvees']} lues, {res['gardees']} gardées, "
                  f"{res['nouvelles']} nouvelles")
            if res["trouvees"] or res["fiches"] or gone:
                build(cfg)
            self._send(200, import_result_page(res, "Idealista", pid), "text/html; charset=utf-8")

        def _import_idealista_json(self, cfg: dict):
            from .sources import idealista
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_UPLOAD:
                return self._json(413, {"erreur": "requête vide ou trop grande"})
            try:
                rows = json.loads(self.rfile.read(size)).get("rows") or []
            except (ValueError, AttributeError):
                return self._json(400, {"erreur": "JSON invalide"})
            res = idealista.import_rows(cfg, rows)
            print(f"  Idealista (Chrome) : {res['trouvees']} lues, {res['gardees']} gardées, "
                  f"{res['nouvelles']} nouvelles")
            if res["trouvees"]:
                build(cfg)
            self._json(200, res)

        def log_message(self, fmt, *args):
            if any(x in self.path for x in ("/api/etat", "/api/ligne", "/api/recherches", "/api/evenements?",
                                            "/api/chrome/")):
                return   # polled every few seconds while a search runs
            print(f"  [{datetime.now():%H:%M:%S}] {self.client_address[0]} {fmt % args}")

    return Handler


def serve(cfg: dict, run_search, build_dashboard, host: str, port: int, search_now: bool, run_ia=None):
    from .chrome import ChromeImport
    from .config import profiles
    from .sources import LABELS, for_country
    searches = profiles(cfg)
    others = [{"id": k, "nom": v["ville"]["nom"]} for k, v in searches.items()]
    chromes, via = {}, []
    for pid, p in searches.items():
        ci = ChromeImport(p, port)
        sites = [n for n in for_country(p["ville"]["pays"]) if ci.handles(n)]
        if sites:
            chromes[pid] = ci
            via += [f"{LABELS[n]} ({p['ville']['nom']})" for n in sites]
    from .notifications import EventLog
    first_cfg = next(iter(searches.values()))
    events = EventLog(resolve(first_cfg, "data/evenements.json"))
    runner = SearchRunner(searches, run_search, build_dashboard, chromes, run_ia, events)
    httpd = ThreadingHTTPServer((host, port), make_handler(searches, runner, build_dashboard, others))
    for p in searches.values():
        build_dashboard(p, others=others)
    print("\nTableaux de bord accessibles :")
    for pid, p in searches.items():
        print(f"  {p['ville']['nom']} : http://localhost:{port}/{pid}/")
        if host in ("0.0.0.0", ""):
            for ip in lan_addresses():
                print(f"      depuis le réseau : http://{ip}:{port}/{pid}/")
    if host in ("0.0.0.0", ""):
        print(f"Application Android : http://{lan_addresses()[0]}:{port}/app/")
    if runner.interval:
        print(f"Recherche automatique toutes les {runner.interval.total_seconds() / 3600:g} h.")
    if runner.watch_every:
        print(f"Veille toutes les {runner.watch_every.total_seconds() / 60:g} min : 1re page des sites lus "
              "directement (nouvelles annonces).")
    if via:
        print("Via votre Chrome à chaque recherche (extension bcn-pisos, sinon Claude in Chrome) : "
              + ", ".join(via) + ".")
    if run_ia and (cfg.get("ia") or {}).get("actif"):
        print("Tri par IA : après chaque recherche, pour les annonces nouvelles ou modifiées.")
    if search_now:
        runner.start()
    elif runner.interval:
        runner.next_auto = datetime.now() + runner.interval
    threading.Thread(target=runner.scheduler, daemon=True).start()
    print("Ctrl+C pour arrêter.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServeur arrêté.")
    finally:
        httpd.server_close()
