"""Country names and time-zone → country lookups, read from the IANA tables that ship
with the tzdata package (no hand-maintained list to drift out of date)."""
import importlib.resources
from functools import lru_cache


def _tab(name: str) -> list[list[str]]:
    text = (importlib.resources.files("tzdata") / "zoneinfo" / name).read_text(encoding="utf-8")
    return [line.split("\t") for line in text.splitlines() if line and not line.startswith("#")]


@lru_cache(maxsize=1)
def countries() -> dict[str, str]:
    """{ISO code: name}, sorted by name."""
    pairs = sorted(((row[0], row[1]) for row in _tab("iso3166.tab")), key=lambda p: p[1])
    return dict(pairs)


@lru_cache(maxsize=1)
def _zone_country() -> dict[str, str]:
    return {row[2]: row[0] for row in _tab("zone.tab") if len(row) >= 3}


def country_for_timezone(tz: str) -> str:
    return _zone_country().get(tz or "", "")


def country_name(code: str) -> str:
    return countries().get((code or "").upper(), "")
