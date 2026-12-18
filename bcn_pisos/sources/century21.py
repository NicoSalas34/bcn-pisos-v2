"""Century 21 (France): the city's rental page (/annonces/location-appartement/v-<ville>/, 20
listings a page, then /page-2/...), newest first. The cards give the rent charges included,
surface, pièces, reference and the start of the description; the listing's own page gives the
full description, charges, deposit, fees, floor and energy figures, read for new listings.

The site's search with filters (/annonces/f/...) is closed to programs by its robots.txt, so
this reads the unfiltered city page: the criteria then filter price and size."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Listing, SourceBlocked
from ..parsing import clean, detect_features, normalize, parse_price, parse_size
from ..villes import district_for

NAME = "century21"
LABEL = "Century 21"
PAYS = "fr"
BASE = "https://www.century21.fr"
PER_PAGE = 20

TRI_DATE = True     # the site's default order (cookie c21_tri=date|desc): newest first


def city_slug(ville: dict) -> str:
    """Century 21 writes the city in lower case, words joined by "+" (le+cres, castelnau+le+lez)."""
    return re.sub(r"[^a-z0-9]+", "+", normalize(ville.get("geocodage") or ville["nom"])).strip("+")


def search_url(ville: dict, page: int, chemin: str | None = None) -> str:
    """e.g. /annonces/location-appartement/v-montpellier/ then .../page-2/ (config `chemin`: the
    path, e.g. "annonces/location-appartement/v-montpellier")."""
    url = f"{BASE}/{(chemin or 'annonces/location-appartement/v-' + city_slug(ville)).strip('/')}/"
    return url if page == 1 else f"{url}page-{page}/"


def _rooms(text: str) -> int | None:
    t = normalize(text)
    if re.search(r"\bstudio\b", t):
        return 0
    m = re.search(r"(\d+)\s*pieces?", t) or re.search(r"\b[ft](\d)\b", t)
    return max(0, int(m.group(1)) - 1) if m else None


def parse_page(html: str, ville: dict) -> list[Listing]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for card in soup.select("div.js-the-property-thumbnail-with-content[data-uid]"):
        uid = card["data-uid"]
        link = card.find("a", href=re.compile(r"/trouver_logement/detail/\d+"))
        if not link:
            continue
        url = link["href"] if link["href"].startswith("http") else BASE + link["href"]
        head = card.select_one(".c-the-property-thumbnail-with-content__col-right h3")
        head_divs = head.find_all("div", recursive=False) if head else []
        place_block = clean(head_divs[0].get_text(" ", strip=True)) if head_divs else ""   # "MONTPELLIER 34 50,02 m 2 , 2 pièces Ref : 70498"
        kind_el = card.select_one(".c-text-theme-heading-3")
        kind = clean(kind_el.get_text(" ", strip=True)) if kind_el else ""                 # "Appartement F2 à louer"
        price_el = card.select_one(".c-text-theme-heading-1")
        price_txt = clean(price_el.get_text(" ", strip=True)) if price_el else ""
        desc_el = card.select_one(".c-text-theme-base")
        desc = clean(desc_el.get_text(" ", strip=True)) if desc_el else ""
        ref = re.search(r"Ref\s*:\s*(\S+)", place_block)
        city = clean(re.split(r"\d", place_block, maxsplit=1)[0]).title()
        dep = re.search(r"\b(\d{2,3})\b", place_block)
        info = re.sub(r"m\s*2\b", "m²", place_block)
        size = parse_size(info)
        img = card.find("img")
        src = (img.get("data-src") or img.get("src") or "") if img else ""
        exclu = card.select_one(".c-the-property-thumbnail-with-content__exclusivity-banner")
        title = re.sub(r"\s*à louer\s*$", "", kind, flags=re.I)
        out.append(Listing(
            source=NAME,
            source_id=uid,
            url=url,
            title=" ".join(x for x in [title, f"{size:g} m²" if size else ""] if x),
            price=parse_price(price_txt),
            size=size,
            rooms=_rooms(info) if _rooms(info) is not None else _rooms(kind),
            address=" ".join(x for x in [city, f"({dep.group(1)})" if dep else ""] if x),
            district=district_for(ville, desc),
            image=(BASE + src if src.startswith("/") else src),
            description=desc,
            features=detect_features(f"{kind} {desc}"),
            fiche=[x for x in [f"Réf. agence : {ref.group(1)}" if ref else "",
                               "Exclusivité" if exclu else "", "Agence Century 21"] if x],
        ))
    return out


def _total(html: str) -> int:
    m = re.search(r"(\d+)\s+annonces?\b", html)
    return int(m.group(1)) if m else 0


# DPE (2021): the class is the worse of the energy class and the emissions class
_ENERGY = [(70, "A"), (110, "B"), (180, "C"), (250, "D"), (330, "E"), (420, "F")]
_GES = [(6, "A"), (11, "B"), (30, "C"), (50, "D"), (70, "E"), (100, "F")]


def dpe_class(energy: float | None, ges: float | None) -> str:
    def cls(v, scale):
        return next((c for lim, c in scale if v <= lim), "G") if v is not None else ""
    found = [c for c in (cls(energy, _ENERGY), cls(ges, _GES)) if c]
    return max(found) if found else ""


def parse_detail(html: str) -> tuple[str, list[str]]:
    """Full description and facts of one listing page."""
    soup = BeautifulSoup(html, "lxml")
    energy = ges = None
    svg = soup.select_one(".c-the-dpe-ges-new-dpe-svg")
    if svg is not None:
        nums = [t.get_text(strip=True) for t in svg.select('g[data-name="chiffres"] tspan')]
        vals = [float(n.replace(",", ".")) for n in nums if re.fullmatch(r"\d+(?:[.,]\d+)?", n)]
        if len(vals) >= 2:
            energy, ges = vals[0], vals[1]
    for tag in soup(["script", "style", "svg", "noscript"]):
        tag.decompose()
    lines = [clean(l) for l in soup.get_text("\n", strip=True).splitlines() if clean(l)]
    desc = ""
    if "Description" in lines:
        i = lines.index("Description")
        stop = next((k for k in range(i + 1, len(lines)) if lines[k] in ("Vue globale", "Équipements", "À savoir")), i + 2)
        desc = "\n".join(lines[i + 1:stop])
    fiche = []

    def first(pattern: str) -> str:
        return next((l for l in lines if re.match(pattern, l, re.I)), "")
    for pattern, name in ((r"Loyer de base\s*:", "Loyer hors charges"),
                          (r"Provision pour charges\s*:|Charges forfaitaires\s*:|Charges\s*:", "Charges"),
                          (r"Dépôt de garantie\s*:", "Dépôt de garantie"),
                          (r"Honoraires charge locataire\s*:", "Honoraires"),
                          (r"Etablissement état des lieux\s*:|Établissement état des lieux\s*:", "État des lieux"),
                          (r"Loyer de référence majoré", "Loyer de référence majoré"),
                          (r"Complément de loyer\s*:", "Complément de loyer"),
                          (r"Étage\s*:", "Étage"), (r"Libre le\s*:", "Disponible le"),
                          (r"Année construction\s*:", "Construit en"), (r"Chauffage\s*:", "Chauffage")):
        line = first(pattern)
        if line:
            value = clean(line.split(":", 1)[1]) if ":" in line else line
            value = re.sub(r"\s*par mois$", "", value)
            if name == "Charges" and re.search(r"régularisation|provision", line, re.I):
                value = re.sub(r",.*$", "", value) + " (provision)"
            fiche.append(f"{name} {value}" if name in ("Disponible le", "Construit en") else f"{name} : {value}")
    if any(l == "Zone soumise à encadrement des loyers" for l in lines):
        fiche.append("Loyer encadré")
    if any(re.fullmatch(r"Meublé", l) for l in lines):
        fiche.append("Meublé")
    if energy is not None or ges is not None:
        cls = dpe_class(energy, ges)
        fiche.append(f"DPE : {cls}" + (f" ({energy:g} kWh/m²/an, {ges:g} kg CO₂/m²/an)" if energy is not None and ges is not None else ""))
    if "Ce bien est proposé par l'agence" in lines:
        i = lines.index("Ce bien est proposé par l'agence")
        if i + 1 < len(lines):
            fiche.append(f"Agence {lines[i + 1]}")
    return desc[:8000], fiche


def fetch(cfg: dict, session, **_) -> list[Listing]:
    scfg = cfg["sources"].get(NAME, {})
    ville = cfg["ville"]
    out: list[Listing] = []
    seen: set[str] = set()
    for page in range(1, int(scfg.get("max_pages", 3)) + 1):
        print(f"    page {page}…")
        html = session.get_html(search_url(ville, page, scfg.get("chemin")), label=f"{NAME}-{page}")
        items = [l for l in (parse_page(html, ville) if html else []) if l.source_id not in seen]
        if not items:
            break
        seen.update(l.source_id for l in items)
        out += items
        if len(items) < PER_PAGE or f"/page-{page + 1}/" not in html:
            break
    return out


def fetch_details(cfg: dict, session, store, limit: int) -> int:
    """Reads the own page of new listings (the cards cut the description)."""
    n = 0
    for uid, _, url in store.missing_details(NAME, limit):
        try:
            html = session.get_html(url, label=f"{NAME}-fiche") if url else ""
        except SourceBlocked:
            break
        except Exception:      # network trouble: try again at the next search
            continue
        desc, fiche = parse_detail(html) if html else ("", [])
        store.save_details(uid, desc, fiche)   # saved even when empty (listing gone): not read again
        n += bool(desc)
    return n
