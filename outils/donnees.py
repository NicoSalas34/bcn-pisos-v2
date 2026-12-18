"""The collector's data, kept encrypted on the `donnees` branch (one single commit, force-pushed).

Files on the branch (all encrypted with BCN_CLE, see bcn_pisos/coffre.py):
  donnees.tar.gz.chiffre     the SQLite databases, geocache, travel times (data/)
  transports.tar.gz.chiffre  the transport lines downloaded from OpenStreetMap (data/), rarely changed
  appli.json.chiffre         each city's dashboard page, for the Android app
  nouveautes.json.chiffre    the recent listings, for the app's notifications (small)
  journal.txt.chiffre        the full log of the last run (the public log only shows counts)
  empreintes.json            sha256 of each archive's plaintext content: an archive whose content did not
                             change keeps its previous encrypted file (no new blob each run)

  python -m outils.donnees charger BRANCHE DATA       decrypt the branch files into DATA
  python -m outils.donnees sauver DATA BRANCHE SORTIE  write the new branch files into SORTIE
  python -m outils.donnees exporter SORTIE [BRANCHE]   appli, nouveautes, lignes (.json.chiffre)
  python -m outils.donnees journal FICHIER SORTIE      journal.txt.chiffre
  python -m outils.donnees resume                      counts of the last run, for the public log
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import shutil
import sys
import tarfile
from datetime import datetime
from pathlib import Path

from bcn_pisos import coffre

GROUPES = {
    "donnees": lambda p: p.suffix == ".sqlite" and p.name != "demo.sqlite"
                         or p.name in ("geocache.json", "courriels.json", "idealista_api.json") or p.name.startswith("itineraires_"),
    "transports": lambda p: p.name.startswith("transports_") and p.suffix == ".json",
}


def _fichiers(data: Path, groupe: str) -> list[Path]:
    keep = GROUPES[groupe]
    return sorted(p for p in data.rglob("*") if p.is_file() and keep(p))


def _empreinte(data: Path, fichiers: list[Path]) -> str:
    h = hashlib.sha256()
    for f in fichiers:
        h.update(str(f.relative_to(data)).encode() + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def charger(branche: Path, data: Path) -> None:
    k = coffre.cle()
    data.mkdir(parents=True, exist_ok=True)
    n = 0
    for groupe in GROUPES:
        f = branche / f"{groupe}.tar.gz.chiffre"
        if not f.exists():
            continue
        with tarfile.open(fileobj=io.BytesIO(coffre.dechiffrer(f.read_bytes(), k)), mode="r:gz") as tar:
            tar.extractall(data, filter="data")
            n += len(tar.getnames())
    print(f"données chargées : {n} fichiers")


def sauver(data: Path, branche: Path, sortie: Path) -> None:
    k = coffre.cle()
    sortie.mkdir(parents=True, exist_ok=True)
    anciennes = {}
    if (branche / "empreintes.json").exists():
        anciennes = json.loads((branche / "empreintes.json").read_text())
    empreintes = {}
    for groupe in GROUPES:
        fichiers = _fichiers(data, groupe)
        if not fichiers:
            continue
        e = _empreinte(data, fichiers)
        empreintes[groupe] = e
        nom = f"{groupe}.tar.gz.chiffre"
        if anciennes.get(groupe) == e and (branche / nom).exists():
            shutil.copyfile(branche / nom, sortie / nom)
            print(f"{groupe} : inchangé")
            continue
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=9) as tar:
            for f in fichiers:
                tar.add(f, arcname=str(f.relative_to(data)))
        (sortie / nom).write_bytes(coffre.chiffrer(buf.getvalue(), k))
        print(f"{groupe} : {len(fichiers)} fichiers, {len(buf.getvalue()) // 1024} Ko compressés")
    (sortie / "empreintes.json").write_text(json.dumps(empreintes, indent=1) + "\n")


# What the phone downloads: listings fields the notifications use (matching = notifications.matches)
_NOTIF = ("uid", "source", "also", "title", "price", "previous_price", "price_history", "rooms", "size",
          "district", "neighborhood", "address", "url", "image", "first_seen", "meuble", "court_terme",
          "features", "transport", "par_ligne", "itineraire", "trajet_min")
NOUVEAUTES_JOURS = 3


def _pages(cfg: dict) -> list[tuple[str, dict, list[dict], str]]:
    """Each search: (id, cfg, listings as the page shows them, the page's HTML)."""
    import tempfile
    from bcn_pisos.__main__ import build_dashboard
    from bcn_pisos.config import profiles
    searches = profiles(cfg)
    others = [{"id": k, "nom": (v.get("ville") or {}).get("nom") or k} for k, v in searches.items()]
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for pid, p in searches.items():
            p["sortie"]["tableau"] = str(Path(tmp) / f"{pid}.html")
            html = build_dashboard(p, others=others).read_text(encoding="utf-8")
            tag = '<script id="data" type="application/json">'
            i = html.index(tag) + len(tag)
            data = json.loads(html[i:html.index("</script>", i)].replace("<\\/", "</"))
            out.append((pid, p, data["listings"], html))
    return out


def _recent(g: dict, since: str) -> bool:
    hist = g.get("price_history") or []
    return (g.get("first_seen") or "") >= since or bool(hist and (hist[-1].get("date") or "") >= since)


def exporter(sortie: Path, branche: Path | None = None, config: str = "config.yaml") -> None:
    """The files of the Android app (see android/):
      appli.json.chiffre       each city's page (the dashboard, data inside), read when the app opens;
      nouveautes.json.chiffre  the listings new or repriced in the last days, with what the
                               notification filters need: small, read every 30 min in the background;
      lignes.json.chiffre      the bus routes, for the map, read when a bus line is first picked. It
                               rarely changes: kept as is (same encrypted bytes) while its content is
                               the same, so the phone's copy stays valid (ETag)."""
    from datetime import timedelta
    from bcn_pisos.config import load_config, resolve
    from bcn_pisos.notifications import settings
    from bcn_pisos.store import Store

    cfg = load_config(config)
    genere = datetime.now().isoformat(timespec="seconds")
    since = (datetime.now() - timedelta(days=NOUVEAUTES_JOURS)).isoformat(timespec="seconds")
    appli = {"version": 1, "genere": genere, "recherches": []}
    nouv = {"version": 1, "genere": genere, "depuis": since, "recherches": []}
    total = recentes = 0
    for pid, p, listings, html in _pages(cfg):
        store = Store(resolve(p, p["sortie"]["base"]))
        nom = (p.get("ville") or {}).get("nom") or pid
        run = store.last_run() or {}
        appli["recherches"].append({"id": pid, "nom": nom, "page": html, "fin": run.get("finished"),
                                    "reglages": settings(p),
                                    "perso": store.get_meta("perso"), "filtres_notif": store.get_meta("filtres_notif")})
        annonces = []
        for g in listings:
            if not _recent(g, since):
                continue
            a = {k: g[k] for k in _NOTIF if g.get(k) not in (None, [], {}, "")}
            v = g.get("ia") or {}
            a["ia"] = {k: v[k] for k in ("score", "resume", "alertes") if v.get(k) not in (None, [], "")} or None
            annonces.append(a)
        total += len(listings)
        recentes += len(annonces)
        nouv["recherches"].append({"id": pid, "nom": nom, "fin": run.get("finished"),
                                   "ia_actif": bool((p.get("ia") or {}).get("actif")),
                                   "reglages": settings(p), "annonces": annonces})
    sortie.mkdir(parents=True, exist_ok=True)
    k = coffre.cle()
    for nom, obj in (("appli", appli), ("nouveautes", nouv)):
        brut = gzip.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), 9)
        (sortie / f"{nom}.json.chiffre").write_bytes(coffre.chiffrer(brut, k))
        print(f"{nom} : {len(brut) // 1024} Ko compressés")
    print(f"export : {total} annonces actives, {recentes} récentes")
    _lignes(cfg, sortie, branche, k)


def _lignes(cfg: dict, sortie: Path, branche: Path | None, k: bytes) -> None:
    from bcn_pisos.config import profiles
    from bcn_pisos.transports import network
    bus = {}
    for pid, p in profiles(cfg).items():
        reseau = network(p, log=lambda *a: None, fetch=False) or {}
        bus[pid] = {l["id"]: l["traces"] for l in reseau.get("lignes") or [] if l["mode"] == "bus" and l["traces"]}
    brut = json.dumps(bus, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    e = hashlib.sha256(brut).hexdigest()
    f_emp = sortie / "empreintes.json"
    empreintes = json.loads(f_emp.read_text()) if f_emp.exists() else {}
    anciennes = {}
    if branche and (branche / "empreintes.json").exists():
        anciennes = json.loads((branche / "empreintes.json").read_text())
    nom = "lignes.json.chiffre"
    if branche and anciennes.get("lignes") == e and (branche / nom).exists():
        shutil.copyfile(branche / nom, sortie / nom)
        print("lignes : inchangées")
    else:
        (sortie / nom).write_bytes(coffre.chiffrer(gzip.compress(brut, 9), k))
        print(f"lignes : {sum(len(v) for v in bus.values())} lignes de bus")
    empreintes["lignes"] = e
    f_emp.write_text(json.dumps(empreintes, indent=1) + "\n")


def journal(fichier: Path, sortie: Path) -> None:
    sortie.mkdir(parents=True, exist_ok=True)
    (sortie / "journal.txt.chiffre").write_bytes(coffre.chiffrer(fichier.read_bytes(), coffre.cle()))


def resume(config: str = "config.yaml") -> None:
    """Counts only: no city, criteria or site name (a local agency would give the city away).
    This goes to the public log; the details are in the encrypted journal."""
    from bcn_pisos.config import load_config, profiles, resolve
    from bcn_pisos.store import Store
    cfg = load_config(config)
    etat = resolve(cfg, "data/courriels.json")
    if etat.exists():
        d = json.loads(etat.read_text()).get("dernier") or {}
        print(f"boîte d'alertes : {d.get('messages', 0)} e-mails lus, {d.get('alertes', 0)} avec des annonces"
              + (f", {d['en_attente']} en attente" if d.get("en_attente") else ""))
    for i, p in enumerate(profiles(cfg).values(), 1):
        store = Store(resolve(p, p["sortie"]["base"]))
        run = store.last_run() or {}
        sources = list(((run.get("report") or {}).get("sources") or {}).values())
        actives = store.db.execute("SELECT COUNT(*) FROM listings WHERE active=1").fetchone()[0]
        ok = sum(1 for e in sources if e.get("statut") == "ok")
        nouvelles = sum(e.get("nouvelles", 0) or 0 for e in sources)
        prix = sum(e.get("prix_modifies", 0) or 0 for e in sources)
        print(f"recherche {i} : {actives} annonces actives, sites {ok}/{len(sources)} ok,"
              f" {nouvelles} nouvelles, {prix} prix modifiés")
        mails = store.get_meta("courriels") or {}
        if mails:
            print(f"  alertes e-mail : {mails.get('gardees', 0)} annonces gardées sur {mails.get('trouvees', 0)},"
                  f" {mails.get('nouvelles', 0)} nouvelles, {mails.get('retirees', 0)} retirées")
        tri = store.get_meta("tri") or {}
        if tri:
            print(f"  tri : {tri.get('trop_anciennes', 0)} retirées (trop anciennes),"
                  f" {tri.get('sans_nouvelles', 0)} retirées (sans nouvelles)")
        ia = store.get_meta("ia") or {}
        if ia:
            print(f"  IA : {ia.get('statut')}, {ia.get('notees', 0)} notées, {ia.get('restantes', 0)} restantes,"
                  f" {ia.get('reportees', 0)} reportées")


def main(argv: list[str]) -> int:
    cmd, *a = argv or [""]
    if cmd == "charger" and len(a) == 2:
        charger(Path(a[0]), Path(a[1]))
    elif cmd == "sauver" and len(a) == 3:
        sauver(Path(a[0]), Path(a[1]), Path(a[2]))
    elif cmd == "exporter" and len(a) in (1, 2):
        exporter(Path(a[0]), Path(a[1]) if len(a) == 2 else None)
    elif cmd == "journal" and len(a) == 2:
        journal(Path(a[0]), Path(a[1]))
    elif cmd == "resume" and not a:
        resume()
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
