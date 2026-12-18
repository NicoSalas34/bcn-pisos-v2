from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Listing:
    source: str
    source_id: str
    url: str
    title: str = ""
    price: float | None = None          # €/month
    size: float | None = None           # m²
    rooms: int | None = None
    bathrooms: int | None = None
    floor: str | None = None
    address: str = ""
    neighborhood: str = ""
    district: str = ""
    lat: float | None = None
    lon: float | None = None
    image: str = ""
    description: str = ""
    features: list[str] = field(default_factory=list)
    published: str = ""
    geo_precision: str = ""             # "" = position given by the site; "rue" / "quartier" = geocoded
    seasonal: bool = False              # flagged as seasonal/temporary by the site itself
    fiche: list[str] = field(default_factory=list)   # facts given by the site ("DPE : C", "Charges : 40 €")

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.source_id}"

    @property
    def price_m2(self) -> float | None:
        if self.price and self.size:
            return round(self.price / self.size, 2)
        return None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["uid"] = self.uid
        d["price_m2"] = self.price_m2
        return d


class SourceBlocked(Exception):
    """The website refused the request (anti-bot protection, captcha, 403...)."""


class SourceNotConfigured(Exception):
    """The source needs settings (e.g. API keys) that are missing."""
