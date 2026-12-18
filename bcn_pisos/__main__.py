"""Command line: python -m bcn_pisos [recherche|tableau|ia|demo|serveur] [-r RECHERCHE] [options]"""
from __future__ import annotations

import argparse
import os
from datetime import datetime, timedelta
import sys
import traceback
import webbrowser
from pathlib import Path

from . import dashboard
from .config import load_config, profiles, resolve
from .filters import apply_criteria, dedupe_within_source, too_far
from .geo import fill_missing_positions
from .http import PoliteSession
from .models import SourceBlocked, SourceNotConfigured
from .sources import DIRECTES, LABELS, SOURCES, for_country
from .store import Store, now


def run_search(cfg: dict, only: list[str] | None, pages: int | None, save_html: str | None,
               verbose: bool, chrome=None, veille: bool = False) -> dict:
    """One search (`cfg` from config.profiles). `chrome`: a chrome.ChromeImport (server only) that
    brings the sites refusing programs (Idealista, Leboncoin, SeLoger) through the user's Chrome.
    `veille`: the quick look between two searches (serveur.veille_minutes): the sites read
    directly, and the Chrome ones when the bcn-pisos extension is there, only their first page when it is sorted newest first, nothing withdrawn, and it is
    not recorded as a search (the "Nouveau" badges still cover everything since the last one)."""
    store = Store(resolve(cfg, cfg["sortie"]["base"]))
    ville = cfg.get("ville") or {}
    geocache = resolve(cfg, "data/geocache.json")
    print(f"\n=== {ville.get('nom') or cfg.get('_id') or 'Recherche'}{' (veille)' if veille else ''} ===")
    run_id, started = (None, now()) if veille else store.start_run()
    net = cfg["reseau"]
    session = PoliteSession(net["delai_min"], net["delai_max"], net["timeout"], save_html)
    report = {"sources": {}}

    sources = {n: m for n, m in for_country(ville.get("pays") or "es").items()
               if (n in only if only else (cfg["sources"].get(n) or {}).get("actif", True))}
    if os.environ.get("BCN_CI"):          # cloud collector: never Chrome, never the claude command
        from .tri import sites_verifiables
        sources = {n: m for n, m in sources.items() if n in sites_verifiables()}
        chrome = None
    if veille and chrome is not None:     # a site that asked for a captcha, or is read less often
        sources = {n: m for n, m in sources.items() if not chrome.handles(n) or chrome.due(n)}
    fast = chrome is not None and any(chrome.handles(n) for n in sources) and chrome.wake(veille=veille)
    if fast:
        # the extension reads these sites in the background (several at once) while the sites
        # read directly go on: they come last, when their result is (nearly) there
        chrome.prefetch([n for n in sources if chrome.handles(n)], quick=veille)
        sources = dict(sorted(sources.items(), key=lambda x: x[0] in chrome.pending))
    # sites not sorted newest first are read whole: in the veille, only every
    # `serveur.veille_lente_minutes` (their first page would not show what is new)
    slow_every = float((cfg.get("serveur") or {}).get("veille_lente_minutes", 30) or 0)
    lectures = store.get_meta("lectures") or {}
    for name, module in sources.items():
        scfg = cfg["sources"].get(name, {})
        direct = not (scfg.get("via_chrome") or (chrome is not None and chrome.handles(name)))
        if veille and direct and not getattr(module, "TRI_DATE", False) and slow_every:
            last = lectures.get(name) or ""
            limit = (datetime.now() - timedelta(minutes=slow_every)).isoformat(timespec="seconds")
            if last > limit:
                continue
        if direct:
            lectures[name] = now()
        if veille and (scfg.get("via_chrome") or (chrome is not None and chrome.handles(name))) \
                and not (fast and chrome.handles(name)):
            continue
        if pages:
            scfg["max_pages"] = pages
        if veille:
            if getattr(module, "TRI_DATE", False):
                scfg["max_pages"] = 1
            scfg["fiches_max"] = min(int(scfg.get("fiches_max") or 0), 5)
        print(f"\n▶ {LABELS[name]}")
        if chrome is not None and chrome.handles(name):
            entry = chrome.run(name, quick=veille)
            print(f"  {entry['trouvees']} annonces lues, {entry['gardees']} gardées via Chrome"
                  + (f" ({entry['statut']} : {entry['message']})" if entry["statut"] != "ok" else ""))
            if entry.get("verifiees"):
                print(f"  {entry['verifiees']} annonces absentes des résultats vérifiées sur leur page :"
                      f" {entry.get('disparues', 0)} plus en ligne, retirées")
            report["sources"][name] = entry
            continue
        entry = {"statut": "ok", "message": "", "trouvees": 0, "gardees": 0}
        try:
            found = dedupe_within_source(module.fetch(cfg, session))
            kept, dropped = apply_criteria(found, cfg["recherche"])
            far = [l for l in kept if too_far(l, cfg.get("trajet"))]
            if far:
                kept = [l for l in kept if l not in far]
                dropped["trop loin"] += len(far)
            located = fill_missing_positions(kept, geocache, ville)
            if located:
                print(f"  {located} annonces placées sur la carte d'après leur rue ou quartier")
            stats = store.upsert(kept, started)
            gone = checked = 0
            if found and not veille:
                # read but no longer matching the criteria; then the listings missing from the
                # pages read, checked on their own page; last, those not seen for N days
                ids = {l.uid for l in kept}
                gone = store.deactivate_uids([l.uid for l in found if l.uid not in ids])
                from .verification import check_missing
                checked, verified_gone = check_missing(cfg, name, module, session, store, started)
                if hasattr(module, "deactivate_cutoff"):
                    cutoff = module.deactivate_cutoff(cfg, started)
                else:
                    from .importer import cutoff as days_cutoff
                    cutoff = days_cutoff(cfg, name, started, default=3)
                gone += verified_gone + store.deactivate_missing(name, cutoff)
                if checked:
                    print(f"  {checked} annonces absentes des pages lues vérifiées sur leur fiche :"
                          f" {verified_gone} plus en ligne")
            entry.update(trouvees=len(found), gardees=len(kept), **stats, disparues=gone, verifiees=checked)
            if hasattr(module, "fetch_details") and found:
                n = module.fetch_details(cfg, session, store, int(scfg.get("fiches_max") or 0))
                if n:
                    entry["fiches"] = n
                    print(f"  {n} descriptions complètes lues sur les fiches")
            if not found:
                entry["statut"] = "vide"
                entry["message"] = ("aucune annonce lue : la structure du site a peut-être changé "
                                    "(relancez avec --save-html pour enregistrer les pages)")
            detail = ", ".join(f"{v} {k}" for k, v in dropped.most_common())
            print(f"  {len(found)} annonces lues, {len(kept)} gardées"
                  f" ({stats['nouvelles']} nouvelles, {stats['prix_modifies']} prix modifiés)")
            if detail:
                print(f"  écartées : {detail}")
            if entry["statut"] == "vide":
                print(f"  ⚠ {entry['message']}")
        except SourceNotConfigured as exc:
            entry.update(statut="non configuré", message=str(exc))
            print(f"  – ignoré : {exc}")
        except SourceBlocked as exc:
            entry.update(statut="bloqué", message=str(exc))
            print(f"  ✗ bloqué : {exc}")
        except Exception as exc:  # keep going with the other sites
            entry.update(statut="erreur", message=f"{exc.__class__.__name__}: {exc}")
            print(f"  ✗ erreur : {exc.__class__.__name__}: {exc}")
            if verbose:
                traceback.print_exc()
        report["sources"][name] = entry

    store.set_meta("lectures", lectures)
    # listings stored before their street could be located (Idealista, Pisos.com)
    store.locate_missing(lambda ls: fill_missing_positions(ls, geocache, ville))
    if not veille:
        from .transports import network
        network(cfg)            # downloads the transport lines when missing or old
    from .itineraires import update
    update(cfg, store.active_listings())   # real travel times to `trajet` (new positions only)
    if not veille:
        store.finish_run(run_id, report)
    return report


def run_ia(cfg: dict, all_again: bool = False) -> dict | None:
    """AI ranking of the listings that are new or changed (config section `ia`)."""
    if not (cfg.get("ia") or {}).get("actif"):
        return None
    from .ia import score_listings
    print("\n▶ Tri par IA")
    return score_listings(cfg, all_again=all_again)


def build_dashboard(cfg: dict, demo: bool = False, others: list[dict] | None = None) -> Path:
    """`cfg`: one search. `others`: [{id, nom}] of all searches, for the dashboard's city switcher."""
    from .itineraires import lookup
    from .transports import network
    store = Store(resolve(cfg, cfg["sortie"]["base"]))
    out = resolve(cfg, cfg["sortie"]["tableau"])
    return dashboard.build(store.active_listings(), out, store.last_run(), cfg["recherche"], demo=demo,
                           trajet=cfg.get("trajet"), ia=store.ia_all(), ia_etat=store.get_meta("ia"),
                           ville=cfg.get("ville"), reseau=network(cfg, log=lambda *a: None, fetch=False),
                           itineraires=lookup(cfg),
                           transports=cfg.get("transports"), recherche_id=cfg.get("_id"),
                           recherches=others,
                           sources=list(for_country((cfg.get("ville") or {}).get("pays") or "es")))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m bcn_pisos",
                                 description="Recherche d'appartements à louer (une ou plusieurs villes)")
    ap.add_argument("commande", nargs="?", default="recherche",
                    choices=["recherche", "tableau", "demo", "serveur", "ia", "courriels", "tri"],
                    help="recherche (défaut) : récupère les annonces, les fait noter par l'IA puis génère "
                         "le tableau de bord ; tableau : régénère seulement le tableau ; "
                         "ia : fait noter par l'IA les annonces sans avis ; demo : tableau avec données fictives ; "
                         "serveur : sert le tableau sur le réseau local et relance les recherches ; "
                         "courriels : lit les alertes e-mail des sites (boîte GMAIL_ADRESSE) ; "
                         "tri : retire les annonces sans doute louées (collecte cloud)")
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("-r", "--recherche", help="recherche(s) à lancer, séparées par des virgules "
                                              "(défaut : toutes celles de config.yaml)")
    ap.add_argument("-s", "--sources", help="sites à interroger, séparés par des virgules "
                                            f"({','.join(SOURCES)})")
    ap.add_argument("-p", "--pages", type=int, help="nombre de pages par site (remplace la config)")
    ap.add_argument("--save-html", metavar="DOSSIER", help="enregistre les pages téléchargées (diagnostic)")
    ap.add_argument("--no-open", action="store_true", help="n'ouvre pas le navigateur")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--port", type=int, help="serveur : port (remplace la config)")
    ap.add_argument("--hote", help="serveur : adresse d'écoute, 0.0.0.0 = tout le réseau local, "
                                   "127.0.0.1 = cet ordinateur seulement (remplace la config)")
    ap.add_argument("--chercher", action="store_true", help="serveur : lance une recherche au démarrage")
    ap.add_argument("--sans-ia", action="store_true", help="recherche : ne pas faire noter les annonces par l'IA")
    ap.add_argument("--tout", action="store_true", help="ia : renoter toutes les annonces, même déjà notées")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if not Path(args.config).exists() and not Path(args.config + ".chiffre").exists():
        print(f"(pas de {args.config} : critères par défaut)")
    try:
        all_searches = profiles(cfg)
    except ValueError as exc:
        ap.error(str(exc))
    wanted = [s.strip() for s in args.recherche.split(",")] if args.recherche else list(all_searches)
    unknown = [s for s in wanted if s not in all_searches]
    if unknown:
        ap.error(f"recherche inconnue : {', '.join(unknown)} (connues : {', '.join(all_searches)})")
    others = [{"id": k, "nom": v["ville"]["nom"]} for k, v in all_searches.items()]

    if args.commande == "serveur":
        from .server import serve
        scfg = cfg["serveur"]
        serve(cfg, run_search, build_dashboard, args.hote or scfg["hote"], args.port or scfg["port"],
              args.chercher, run_ia)
        return 0

    if args.commande == "courriels":
        from .courriels import importer
        importer(cfg, [all_searches[p] for p in wanted])
        return 0

    if args.commande == "tri":
        from .tri import trier_tout
        trier_tout([all_searches[p] for p in wanted])
        return 0

    if args.commande == "demo":
        from .demo import make_demo
        demo = next(iter(all_searches.values()))
        demo["sortie"]["base"] = "data/demo.sqlite"
        demo["sortie"]["tableau"] = "tableau_de_bord_demo.html"
        make_demo(resolve(demo, demo["sortie"]["base"]))
        outs = [build_dashboard(demo, demo=True)]
    else:
        only = [s.strip() for s in args.sources.split(",")] if args.sources else None
        bad = [s for s in only or [] if s not in LABELS]
        if bad:
            ap.error(f"source inconnue : {', '.join(bad)} ({', '.join(LABELS)})")
        if args.commande == "recherche":
            print(f"Recherche lancée le {now()}")
        outs = []
        for pid in wanted:
            p = all_searches[pid]
            if args.commande == "recherche":
                run_search(p, only, args.pages, args.save_html, args.verbose)
                if not args.sans_ia:
                    run_ia(p)
            elif args.commande == "ia":
                p.setdefault("ia", {})["actif"] = True
                run_ia(p, all_again=args.tout)
            outs.append(build_dashboard(p, others=others))

    for out in outs:
        print(f"\nTableau de bord : {out}")
    if cfg["sortie"].get("ouvrir_navigateur") and not args.no_open and outs:
        webbrowser.open(outs[0].resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
