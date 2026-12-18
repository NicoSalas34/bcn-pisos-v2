"""Listings that arrive through the portals' own alert e-mails (sites that refuse programs:
Idealista, Yaencontre, SeLoger, PAP, Figaro Immo, Ouest-France Immo, Leboncoin).

The alerts are set up on the portals' sites with a dedicated Gmail address; the collector reads
that mailbox over IMAP (app password, secrets GMAIL_ADRESSE / GMAIL_MOT_DE_PASSE) and stores the
listings it finds, with the same criteria, positions and withdrawal rules as the sites read
directly (importer.import_listings).

Safety (the e-mails are untrusted input):
 - only e-mails that Gmail itself authenticated (DMARC or DKIM pass) for a portal's domain;
 - no page of the portals is ever opened: only their e-mail link trackers (a sub-domain of the
   portal, never the site itself), one redirect at a time, to learn the listing's address;
 - each e-mail is read once (data/courriels.json keeps a hash of the ones already read).

The e-mails differ from one portal to the next and change over time, so they are not read with
one parser per portal: a listing is the largest block around a link that holds one listing only
(one listing address, or one price when the links go through a tracker); its price, area, rooms,
type and place are read from the block's text.
"""
from __future__ import annotations

import email
import email.utils
import hashlib
import imaplib
import json
import re
from datetime import datetime, timedelta
from email import policy
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .config import resolve
from .models import Listing
from .parsing import clean, detect_features, parse_size
from .villes import district_for

# (source, the portal's e-mail domain, its listing pages' host(s), the listing id in their path)
PORTAILS = [
    ("idealista", "idealista.com", {"www.idealista.com", "idealista.com"}, r"/inmueble/(\d+)"),
    ("yaencontre", "yaencontre.com", {"www.yaencontre.com", "yaencontre.com"},
     r"/inmueble-(?:\d+-)?(\d+)/?$"),
    ("seloger", "seloger.com", {"www.seloger.com", "seloger.com"},
     r"/annonces?/.+/([A-Za-z0-9]{8,})(?:\.htm)?/?$"),
    ("figaro", "lefigaro.fr", {"immobilier.lefigaro.fr"}, r"/annonces?/annonce-(\d+)\.html"),
    ("ouestfrance", "ouestfrance-immo.com", {"www.ouestfrance-immo.com", "ouestfrance-immo.com"},
     r"-(\d{5,})\.htm$"),
    ("pap", "pap.fr", {"www.pap.fr", "pap.fr"}, r"-r(\d{5,})/?$"),
    ("leboncoin", "leboncoin.fr", {"www.leboncoin.fr", "leboncoin.fr"}, r"/(?:ad/)?[a-z_]+/(\d{6,})"),
]
SOURCES_COURRIEL = [p[0] for p in PORTAILS]

JOURS_LUS = 7              # e-mails of the last N days are looked at (each one read once)
JOURS_RETRAIT = 10         # a listing no e-mail has mentioned for N days is withdrawn
MAX_RESOLUTIONS = 120      # tracker links followed per run, at most

_PRIX = re.compile(r"(\d{1,3}(?:[.\s\u202f\xa0]\d{3})+|\d{3,5})(?:,\d{1,2})?\s*€")
_TYPE = re.compile(r"^(?:Piso|Pisos|Estudio|Ático|Atico|Apartamento|Casa|Chalet|Dúplex|Duplex|Loft|Planta baja|"
                   r"Habitación|Appartement|APPARTEMENT|APARTMENT|Studio|STUDIO|Maison|MAISON|Chambre|CHAMBRE|"
                   r"Loft|T\d\b|F\d\b|\d+ pièces?\b|Location\b)")
_CHAMBRE = re.compile(r"^(?:Chambre|CHAMBRE|Habitación|Habitacion|Colocation|COLOCATION)\b|chambre en colocation|"
                      r"colocation à louer|habitación en piso|piso compartido", re.I)
_CTA = re.compile(r"^(?:voir|ver|see|découvrir|consulter|más|plus de)\b", re.I)
_IMG_EXCLUE = re.compile(r"logo|icon|/rsc/|open\.aspx|seguimiento|pixel|spacer|tracking|badge|app[_-]?store|"
                         r"google[_-]?play|facebook|twitter|instagram|linkedin|youtube|tiktok", re.I)


# ------------------------------------------------------------------ links

def _portail(host: str):
    host = (host or "").lower()
    for p in PORTAILS:
        if host == p[1] or host.endswith("." + p[1]):
            return p
    return None


def cle_annonce(url: str) -> tuple[str, str, str] | None:
    """(source, listing id, clean url) when `url` is a listing page of a portal."""
    try:
        u = urlsplit(url)
    except ValueError:
        return None
    p = _portail(u.hostname or "")
    if not p or (u.hostname or "").lower() not in p[2]:
        return None
    m = re.search(p[3], u.path)
    if not m:
        return None
    return p[0], m.group(1), f"https://{u.hostname.lower()}{u.path}"


def _traceur(url: str) -> bool:
    """A portal's e-mail link tracker: one of its sub-domains, never its listing pages' host."""
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    p = _portail(u.hostname or "")
    return bool(p) and u.scheme == "https" and (u.hostname or "").lower() not in p[2]


class Resolveur:
    """Follows a tracker link's redirects (without opening the page they lead to)."""

    def __init__(self, timeout: float = 12):
        import requests
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko)"
        self.timeout = timeout
        self.cache: dict[str, str | None] = {}
        self.restantes = MAX_RESOLUTIONS
        self.echecs = 0           # tracker links that led to no listing (blocked, expired...)
        self.refus: set[str] = set()   # trackers that refused a request: not asked again this run

    def __call__(self, url: str) -> tuple[str, str, str] | None:
        if url in self.cache:
            return cle_annonce(self.cache[url]) if self.cache[url] else None
        cur, fin, demande = url, None, False
        for _ in range(4):
            hote = (urlsplit(cur).hostname or "").lower()
            if not _traceur(cur) or self.restantes <= 0 or hote in self.refus:
                break
            self.restantes -= 1
            demande = True
            try:
                r = self.s.get(cur, allow_redirects=False, timeout=self.timeout, stream=True)
                r.close()
            except Exception:
                self.refus.add(hote)
                break
            loc = r.headers.get("Location")
            if r.status_code not in (301, 302, 303, 307, 308) or not loc:
                if r.status_code in (401, 403, 429, 451) or r.status_code >= 500:
                    self.refus.add(hote)
                break
            cur = urljoin(cur, loc)
            if cle_annonce(cur):
                fin = cur
                break
        self.cache[url] = fin
        if fin is None and demande:
            self.echecs += 1
        return cle_annonce(fin) if fin else None


# ------------------------------------------------------------------ listing blocks

class _Doc:
    def __init__(self, html: str):
        self.soup = BeautifulSoup(html, "lxml")
        for t in self.soup(["style", "script", "head", "title"]):
            t.decompose()
        self._txt: dict[int, str] = {}

    def texte(self, el) -> str:
        k = id(el)
        if k not in self._txt:
            self._txt[k] = clean(el.get_text(" "))
        return self._txt[k]


def _prix(texte: str) -> list[float]:
    out = []
    for m in _PRIX.finditer(texte):
        v = float(re.sub(r"[.\s\u202f\xa0]", "", m.group(1)))
        if 150 <= v <= 20000:
            out.append(v)
    return out


def blocs(html: str) -> list[dict]:
    """The listing blocks of an e-mail: {"el", "cle" (source, id, url) or None, "liens" [hrefs]}."""
    doc = _Doc(html)
    liens = [(a, a["href"].strip(), cle_annonce(a["href"].strip())) for a in doc.soup.find_all("a", href=True)]
    cles_de: dict[int, set] = {}

    def cles(el) -> set:
        k = id(el)
        if k not in cles_de:
            cles_de[k] = {c[:2] for a, _, c in liens if c and (a is el or el in a.parents)}
        return cles_de[k]

    groupes: dict[int, dict] = {}
    for a, href, cle in liens:
        if not cle and not _traceur(href):
            continue
        el = a
        while el.parent is not None and el.parent.name not in (None, "[document]", "html", "body"):
            p = el.parent
            t = doc.texte(p)
            if len(t) > 1500:
                break
            if cle:
                if cles(p) - {cle[:2]}:
                    break
            elif cles(p) or len(_prix(t)) > 1:
                break
            el = p
        if not _prix(doc.texte(el)):
            continue
        g = groupes.setdefault(id(el), {"el": el, "cle": cle, "liens": []})
        g["cle"] = g["cle"] or cle
        g["liens"].append((a, href))
    # a block inside another one of the same listing: its links go to the outer one
    out = list(groupes.values())
    for g in list(out):
        for o in out:
            if o is not g and o["el"] in g["el"].parents and \
                    (not g["cle"] or not o["cle"] or g["cle"][:2] == o["cle"][:2]):
                o["liens"] += g["liens"]
                o["cle"] = o["cle"] or g["cle"]
                out.remove(g)
                break
    return out


def _cle_traceur(bloc: dict, href: str) -> tuple[str, str, str] | None:
    """A listing whose tracker link cannot be followed (Ouest-France refuses programs): kept with
    the e-mail's own link (it opens fine on the phone) and an id made from its photo, the same
    from one e-mail to the next (else from its text)."""
    p = _portail(urlsplit(href).hostname or "")
    if not p:
        return None
    img = _image(bloc["el"])
    base = img.split("?")[0] if img else clean(bloc["el"].get_text(" "))
    return p[0], "m" + hashlib.sha256(base.encode()).hexdigest()[:14], href


def _complet(bloc: dict) -> bool:
    """A block that does describe a flat: a type ("T1 Location appartement") and an area."""
    lignes = _lignes(bloc["el"])
    return any(_TYPE.search(l) for l in lignes) and parse_size(" ".join(lignes)) is not None


def _ordre(lien) -> int:
    a, _ = lien
    t = clean(a.get_text(" "))
    return 0 if _CTA.search(t) else 1 if a.find("img") is not None else 2 if t else 3


def _lignes(el) -> list[str]:
    return [x for x in (clean(s) for s in el.stripped_strings) if x and x not in {"|", "·", "•", "-"}]


def _image(el) -> str:
    """The listing's photo: an <img>, or a cell's background (how SeLoger and Figaro show it)."""
    for t in [el, *el.find_all(True)]:
        srcs = []
        if t.name == "img":
            w = re.match(r"\d+", str(t.get("width") or ""))
            if w and int(w.group(0)) < 120:
                continue
            srcs.append(t.get("src") or "")
        srcs.append(t.get("background") or "")
        srcs += re.findall(r"background(?:-image)?\s*:[^;]*url\(['\"]?([^'\")]+)", t.get("style") or "")
        for src in srcs:
            src = src.strip()
            if (src.startswith("https://") and not _IMG_EXCLUE.search(src + " " + (t.get("alt") or ""))
                    and not re.search(r"\.(?:png|gif|svg)(?:\?|$)", src, re.I)):
                return src
    return ""


def _pieces(texte: str) -> int | None:
    """Bedrooms: "2 chambres" / "1 hab.", else rooms minus one ("3 pièces", "T3"), studio = 0."""
    ch = re.search(r"(\d+)\s*(?:chambres?|habs?\.?(?!\w)|habitaci|dormitori|bedrooms?)", texte, re.I)
    pc = re.search(r"(\d+)\s*pi[eè]ces?\b", texte, re.I) or re.search(r"\b[TF](\d)\b", texte)
    if ch and pc:                       # "1 pièce · 1 chambre" is a studio
        return min(int(ch.group(1)), max(0, int(pc.group(1)) - 1))
    if ch:
        return int(ch.group(1))
    if pc:
        return max(0, int(pc.group(1)) - 1)
    if re.search(r"\b(?:studio|estudio)\b", texte, re.I):
        return 0
    return None


def _lieu(lignes: list[str], ville: dict) -> tuple[int, str, str] | None:
    """(index of the line, neighbourhood, postcode) from the first line naming the city."""
    noms = [n for n in {ville.get("nom"), ville.get("geocodage")} if n]
    motif = re.compile(r"(?<!\w)(" + "|".join(re.escape(n) for n in noms) + r")(?!\w)", re.I)
    for i, l in enumerate(lignes):
        m = motif.search(l)
        if not m:
            continue
        cp = re.search(r"\b(\d{5})\b", l)
        avant = re.sub(r"(?:\s+(?:en|à|a|in)|[,\-–·])\s*$", "", l[:m.start()].strip()).strip(" ,")
        quartier = clean(avant.split(",")[-1]) if avant else ""
        if quartier and (_TYPE.search(quartier) or re.search(r"\d", quartier) or len(quartier) > 40):
            quartier = ""
        if not quartier and i + 1 < len(lignes) and district_for(ville, lignes[i + 1]):
            quartier = lignes[i + 1]        # "Montpellier (34)" then "Antigone" (not an agency's name)
        return i, quartier, cp.group(1) if cp else ""
    return None


def annonce(bloc: dict, cle: tuple[str, str, str], ville: dict, date: str) -> Listing | None:
    el = bloc["el"]
    lignes = [l for l in _lignes(el) if not _CTA.search(l) or len(l) > 40]
    texte = " ".join(lignes)
    lieu = _lieu(lignes, ville)
    if lieu is None:                          # not this search's city
        return None
    prix = _prix(texte)
    titre = next((l for l in lignes if _TYPE.search(l)), "")
    if _CHAMBRE.search(titre) or _CHAMBRE.search(texte[:200]):   # a room in a shared flat
        return None
    _, quartier, cp = lieu
    if not titre:
        titre = " ".join(x for x in ["Logement", quartier] if x)
    elif quartier and quartier.lower() not in titre.lower():
        titre = f"{titre} — {quartier}"
    source, rid, url = cle
    return Listing(
        source=source, source_id=rid, url=url, title=titre, price=prix[0] if prix else None,
        size=parse_size(texte), rooms=_pieces(texte),
        address=" ".join(x for x in [cp, ville.get("nom") or ""] if x),
        neighborhood=quartier, district=district_for(ville, quartier, titre),
        image=_image(el), description=texte[:1200], features=detect_features(texte),
        published=date, fiche=["Reçue par alerte e-mail"],
    )


def _ville_de(source: str, texte: str, recherches: list[dict]) -> dict | None:
    """The search a listing belongs to: same country as the portal, its city named in the block."""
    from .sources import SOURCES
    pays = getattr(SOURCES.get(source), "PAYS", None)
    cands = [p for p in recherches if (p.get("ville") or {}).get("pays") == pays]
    for p in cands:
        noms = [n for n in {p["ville"].get("nom"), p["ville"].get("geocodage")} if n]
        if any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", texte, re.I) for n in noms):
            return p
    return None


def lire_message(raw: bytes, recherches: list[dict], resoudre) -> dict[str, list[Listing]]:
    """The listings of one e-mail, by search id ({} when it is not an authenticated portal alert)."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    if not authentifie(msg):
        return {}
    corps = msg.get_body(preferencelist=("html",))
    if corps is None:
        return {}
    try:
        html = corps.get_content()
    except Exception:
        return {}
    try:
        date = email.utils.parsedate_to_datetime(msg["Date"]).astimezone().replace(tzinfo=None)
        date = date.isoformat(timespec="seconds")
    except Exception:
        date = ""
    out: dict[str, dict[str, Listing]] = {}
    for b in blocs(html):
        cle = b["cle"]
        if not cle:
            liens = sorted(b["liens"], key=_ordre)
            for lien in liens[:2]:
                cle = resoudre(lien[1])
                if cle:
                    break
            if not cle:
                cle = _cle_traceur(b, liens[0][1])
                if cle and not _complet(b):     # the e-mail's header ("jusqu'à 850 €"), not a listing
                    cle = None
        if not cle:
            continue
        p = _ville_de(cle[0], clean(b["el"].get_text(" ")), recherches)
        if p is None:
            continue
        l = annonce(b, cle, p["ville"], date)
        if l is None:
            continue
        mieux = out.setdefault(p["_id"], {}).get(l.uid)
        if mieux is None or len(l.description) > len(mieux.description):
            out[p["_id"]][l.uid] = l
    return {k: list(v.values()) for k, v in out.items()}


def authentifie(msg) -> bool:
    """Gmail's own verdict (the topmost Authentication-Results, added by mx.google.com): DMARC or
    DKIM passed for one of the portals' domains. A forged sender or header is refused."""
    res = msg.get_all("Authentication-Results") or []
    if not res or not str(res[0]).strip().startswith("mx.google.com"):
        return False
    r = str(res[0])
    domaines = [d for d in re.findall(r"header\.from=([\w.-]+)", r) if "dmarc=pass" in r] \
        + re.findall(r"dkim=pass header\.i=@?([\w.-]+)", r)
    return any(_portail(d) for d in domaines)


# ------------------------------------------------------------------ mailbox

def _empreinte(msgid: str) -> str:
    return hashlib.sha256(msgid.strip().encode()).hexdigest()[:20]


def messages_gmail(adresse: str, mot_de_passe: str, deja: set[str], jours: int = JOURS_LUS):
    """[(fingerprint, raw e-mail)] of the INBOX e-mails of the last `jours` days not read yet."""
    m = imaplib.IMAP4_SSL("imap.gmail.com", timeout=60)
    m.login(adresse, mot_de_passe)
    try:
        m.select("INBOX", readonly=True)
        depuis = (datetime.now() - timedelta(days=jours)).strftime("%d-%b-%Y")
        _, data = m.search(None, "SINCE", depuis)
        out = []
        for i in data[0].split():
            _, h = m.fetch(i, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            msgid = email.message_from_bytes(h[0][1]).get("Message-ID") or f"sans-id-{i.decode()}"
            e = _empreinte(msgid)
            if e in deja:
                continue
            _, raw = m.fetch(i, "(BODY.PEEK[])")
            out.append((e, raw[0][1]))
        return out
    finally:
        try:
            m.logout()
        except Exception:
            pass


def importer(cfg_global: dict, recherches: list[dict], messages=None, resoudre=None) -> dict:
    """Reads the new alert e-mails and stores their listings. `messages`: [(fingerprint, raw)]
    (tests); by default the Gmail mailbox of GMAIL_ADRESSE / GMAIL_MOT_DE_PASSE."""
    import os

    from .importer import import_listings
    from .store import Store, now

    etat_f = resolve(cfg_global, "data/courriels.json")
    etat = json.loads(etat_f.read_text()) if etat_f.exists() else {}
    lus = etat.get("lus") or {}
    if messages is None:
        adresse = os.environ.get("GMAIL_ADRESSE", "").strip()
        mdp = os.environ.get("GMAIL_MOT_DE_PASSE", "").replace(" ", "").strip()
        if not adresse or not mdp:
            print("alertes e-mail : pas d'accès à la boîte (GMAIL_ADRESSE / GMAIL_MOT_DE_PASSE)")
            return {"statut": "non configuré"}
        messages = messages_gmail(adresse, mdp, set(lus))
    resoudre = resoudre or Resolveur()
    par_recherche: dict[str, list[Listing]] = {}
    alertes = 0
    lus_ici = 0
    for empreinte, raw in messages:
        if getattr(resoudre, "restantes", 1) <= 0:     # the rest waits for the next run
            break
        lus_ici += 1
        try:
            trouvees = lire_message(raw, recherches, resoudre)
        except Exception as exc:          # one odd e-mail must not stop the others
            print(f"  e-mail illisible : {exc.__class__.__name__}: {exc}")
            trouvees = {}
        alertes += bool(trouvees)
        for pid, ls in trouvees.items():
            par_recherche.setdefault(pid, []).extend(ls)
        lus[empreinte] = now()
    rapport = {"messages": lus_ici, "alertes": alertes, "recherches": {}}
    for p in recherches:
        found = par_recherche.get(p["_id"], [])
        store = Store(resolve(p, p["sortie"]["base"]))
        entree = {"trouvees": 0, "gardees": 0, "nouvelles": 0, "retirees": 0}
        for source in SOURCES_COURRIEL:
            ls = [l for l in found if l.source == source]
            if ls:
                for l in ls:            # keep the description read on the site earlier, if any
                    old = store.db.execute("SELECT data FROM listings WHERE uid=?", (l.uid,)).fetchone()
                    if old:
                        d = json.loads(old["data"])
                        if len(d.get("description") or "") > len(l.description):
                            l.description, l.fiche = d["description"], d.get("fiche") or l.fiche
                        l.lat, l.lon = l.lat or d.get("lat"), l.lon or d.get("lon")
                        l.geo_precision = l.geo_precision or d.get("geo_precision") or ""
                        l.image = l.image or d.get("image") or ""
                p.setdefault("sources", {}).setdefault(source, {})["jours_avant_retrait"] = JOURS_RETRAIT
                r = import_listings(p, source, ls)
                entree["trouvees"] += r["trouvees"]
                entree["gardees"] += r["gardees"]
                entree["nouvelles"] += r.get("nouvelles", 0)
                entree["retirees"] += r["retirees"]
                ecartees = ", ".join(f"{v} {k}" for k, v in r["ecartees"].items())
                print(f"  {p['ville']['nom']} · {source} : {r['trouvees']} lues, {r['gardees']} gardées,"
                      f" {r.get('nouvelles', 0)} nouvelles" + (f" (écartées : {ecartees})" if ecartees else ""))
            else:                       # no e-mail about them lately: withdrawn after N days
                from .importer import cutoff
                p.setdefault("sources", {}).setdefault(source, {})["jours_avant_retrait"] = JOURS_RETRAIT
                entree["retirees"] += store.deactivate_missing(source, cutoff(p, source, now(), JOURS_RETRAIT))
        store.set_meta("courriels", {**entree, "date": now()})
        rapport["recherches"][p["_id"]] = entree
        if found:
            from .itineraires import update
            update(p, store.active_listings())
    # forget fingerprints older than the window looked at (plus a margin)
    limite = (datetime.now() - timedelta(days=JOURS_LUS + 7)).isoformat(timespec="seconds")
    etat["lus"] = {k: v for k, v in lus.items() if v >= limite}
    etat["dernier"] = {"date": now(), "messages": lus_ici, "alertes": alertes,
                       "en_attente": len(messages) - lus_ici}
    etat_f.parent.mkdir(parents=True, exist_ok=True)
    etat_f.write_text(json.dumps(etat, indent=1))
    if getattr(resoudre, "echecs", 0):
        print(f"  {resoudre.echecs} liens de suivi sans annonce au bout (bloqués, expirés ou hors annonce)")
    print(f"alertes e-mail : {lus_ici} messages nouveaux, {alertes} avec des annonces"
          + (f", {len(messages) - lus_ici} remis au prochain passage" if len(messages) > lus_ici else ""))
    return rapport
