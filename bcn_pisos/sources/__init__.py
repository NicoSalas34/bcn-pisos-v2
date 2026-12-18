"""Sites the program reads. Each module declares PAYS (country code): a search only uses the
sites of its city's country (config `recherches.<id>.ville.pays`)."""
from . import (bienici, century21, citya, courreau, enalquiler, entreparticuliers, era, figaro, foncia,
               fotocasa, guyhoquet, habitaclia, idealista, lamy, laforet, leboncoin, locservice, milanuncios,
               orpi, ouestfrance, pap, paruvendu, pisos, seloger, wallapop, yaencontre)

SOURCES = {
    # Spain
    idealista.NAME: idealista,
    fotocasa.NAME: fotocasa,
    habitaclia.NAME: habitaclia,
    pisos.NAME: pisos,
    wallapop.NAME: wallapop,           # the site's public search API
    enalquiler.NAME: enalquiler,
    milanuncios.NAME: milanuncios,     # via Chrome
    yaencontre.NAME: yaencontre,       # via Chrome
    # France
    bienici.NAME: bienici,
    locservice.NAME: locservice,
    paruvendu.NAME: paruvendu,
    entreparticuliers.NAME: entreparticuliers,
    foncia.NAME: foncia,
    orpi.NAME: orpi,                   # agency networks, read directly
    laforet.NAME: laforet,
    century21.NAME: century21,
    citya.NAME: citya,
    guyhoquet.NAME: guyhoquet,
    era.NAME: era,
    lamy.NAME: lamy,
    courreau.NAME: courreau,
    leboncoin.NAME: leboncoin,     # via Chrome
    seloger.NAME: seloger,         # via Chrome
    pap.NAME: pap,                 # via Chrome
    figaro.NAME: figaro,           # via Chrome
    ouestfrance.NAME: ouestfrance, # via Chrome
}

# Sites read with plain HTTP, no browser: the only ones the cloud collector (BCN_CI=1) reads.
# The others refuse programs; in the v2 they arrive through their own alert e-mails.
# Wallapop: refuses GitHub's servers (HTTP 403, 2026-12-18), so not in the cloud collector.
DIRECTES = {"fotocasa", "habitaclia", "pisos", "enalquiler", "bienici", "locservice", "paruvendu",
            "entreparticuliers", "foncia", "orpi", "laforet", "century21", "citya", "guyhoquet", "era", "lamy",
            "courreau"}

LABELS = {
    "idealista": "Idealista",
    "fotocasa": "Fotocasa",
    "habitaclia": "Habitaclia",
    "pisos": "Pisos.com",
    "wallapop": "Wallapop",
    "enalquiler": "Enalquiler",
    "paruvendu": "ParuVendu",
    "entreparticuliers": "Entreparticuliers",
    "bienici": "Bien'ici",
    "locservice": "LocService",
    "foncia": "Foncia",
    "leboncoin": "Leboncoin",
    "seloger": "SeLoger",
    "milanuncios": "Milanuncios",
    "yaencontre": "Yaencontre",
    "orpi": "Orpi",
    "laforet": "Laforêt",
    "century21": "Century 21",
    "citya": "Citya",
    "guyhoquet": "Guy Hoquet",
    "era": "ERA",
    "lamy": "Lamy (ex-Nexity)",
    "courreau": "Agence du Courreau",
    "pap": "PAP",
    "figaro": "Figaro Immo",
    "ouestfrance": "Ouest-France Immo",
}


def for_country(pays: str) -> dict:
    """The sites of one country, in reading order."""
    return {name: m for name, m in SOURCES.items() if getattr(m, "PAYS", "es") == pays}
