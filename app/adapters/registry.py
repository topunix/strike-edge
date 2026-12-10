"""Venue name -> adapter class. The one place that knows which adapters exist.

Code outside app/adapters asks the registry instead of branching on venue names.
"""

from __future__ import annotations

from app.adapters.contract import VenueAdapter
from app.adapters.hyperliquid import HyperliquidAdapter
from app.adapters.okx import OkxAdapter
from app.adapters.strike import StrikeAdapter
from app.config import ALL_VENUES, STRIKE, MarketMap

ADAPTERS: dict[str, type[VenueAdapter]] = {
    a.venue: a for a in (StrikeAdapter, HyperliquidAdapter, OkxAdapter)
}
COMPETITORS: tuple[str, ...] = tuple(v for v in ALL_VENUES if v != STRIKE)
assert tuple(ADAPTERS) == ALL_VENUES, "every venue needs exactly one adapter"


def native_symbol(venue: str, market: MarketMap) -> str | None:
    """The venue's identifier for a market, or None when the venue does not list it."""
    return ADAPTERS[venue].native_symbol(market)


def lists(venue: str, market: MarketMap) -> bool:
    return native_symbol(venue, market) is not None
