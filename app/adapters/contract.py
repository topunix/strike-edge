"""The venue adapter interface and the per-market, per-venue data contract.

Every venue (Strike, Hyperliquid, OKX, and any added later) implements `VenueAdapter`, and every
adapter must pass tests/test_adapter_contract.py.

Data states. Each market on each venue is in exactly one of three states, kept distinct everywhere:

- `available`: the venue lists the market and fresh data was retrieved.
- `not_listed`: the venue does not list the market. Only a successful market listing (or the
  symbol map built from one) may conclude this; a failed request never does.
- `unavailable`: the venue lists the market, but data could not be retrieved, or the last data
  retrieved is stale (older than STALE_AFTER_MS).

Missing values are None, never 0. A zero funding rate is 0.0.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from app import calc
from app.adapters.base import UpstreamClient
from app.config import STALE_AFTER_MS, MarketMap
from app.models import Book, FundingPoint, Quote

AVAILABLE = "available"
NOT_LISTED = "not_listed"
UNAVAILABLE = "unavailable"
STATUSES = (AVAILABLE, NOT_LISTED, UNAVAILABLE)

PERPETUAL = "perpetual"


@dataclass(frozen=True)
class ListedMarket:
    """One market as a venue lists it (from the venue's own market list)."""

    venue: str
    native_symbol: str  # exactly as the venue names it, e.g. "BTC", "xyz:GOLD", "BTC-USDT-SWAP"
    base: str  # the venue's base asset name, e.g. "BTC", "GOLD"
    quote: str  # quote currency, e.g. "USD", "USDT"
    settle: str  # margin and settlement currency, e.g. "USDC", "USDT", "BTC"
    contract_type: str  # PERPETUAL for every market the app compares
    linear: bool  # True: sized in base units and settled in the quote's stablecoin; False: inverse
    group: str | None = None  # venue sub-market, e.g. a Hyperliquid HIP-3 dex name
    active: bool = True  # False when the venue marks it delisted or not trading


@dataclass(frozen=True)
class MarketData:
    """Common data contract for one market on one venue."""

    venue: str
    market: str  # normalized market identifier (Strike-style, e.g. "BTC-USD")
    native_symbol: str | None  # None only when not listed
    status: str  # one of STATUSES
    funding_rate: float | None  # per native interval
    funding_interval_hours: float | None
    funding_rate_per_hour: float | None
    maker_fee: float | None  # fraction of notional; negative is a rebate
    taker_fee: float | None
    bid_depth_usd: float | None  # sum of price x size over the fetched bid levels
    ask_depth_usd: float | None
    source_ts_ms: int | None  # venue's own timestamp for the quote
    retrieved_ts_ms: int | None  # when we received it
    staleness_ms: int | None  # now minus source_ts_ms
    stale: bool


def depth_usd(levels) -> float | None:
    """USD value of the fetched book levels on one side; None when there is no book."""
    if levels is None:
        return None
    return sum(p * q for p, q in levels)


def build_market_data(
    venue: str,
    market: str,
    native_symbol: str | None,
    quote: Quote | None,
    book: Book | None,
    maker_fee: float | None,
    taker_fee: float | None,
    now_ms: int,
) -> MarketData:
    """Assemble the contract from a quote and a book. Never turns a missing value into 0."""
    if native_symbol is None:
        return MarketData(venue, market, None, NOT_LISTED, None, None, None, None, None,
                          None, None, None, None, None, False)  # fmt: skip
    f = quote.funding if quote else None
    src = quote.source_ts_ms if quote else None
    stale = quote is None or calc.is_stale(src, now_ms, STALE_AFTER_MS)
    return MarketData(
        venue=venue,
        market=market,
        native_symbol=native_symbol,
        status=UNAVAILABLE if stale else AVAILABLE,
        funding_rate=f.rate_per_interval if f else None,
        funding_interval_hours=f.interval_hours if f else None,
        funding_rate_per_hour=f.rate_per_hour if f else None,
        maker_fee=maker_fee,
        taker_fee=taker_fee,
        bid_depth_usd=depth_usd(book.bids) if book else None,
        ask_depth_usd=depth_usd(book.asks) if book else None,
        source_ts_ms=src,
        retrieved_ts_ms=quote.fetch_ts_ms if quote else None,
        staleness_ms=None if src is None else max(0, now_ms - src),
        stale=stale,
    )


class VenueAdapter(ABC):
    """What every venue provides. Requests go through the venue's own UpstreamClient.

    Failures raise (UpstreamError or a parse error). An empty result means the venue answered
    and had nothing, so callers can tell "not listed" from "could not be retrieved".
    """

    venue: ClassVar[str]
    client: UpstreamClient

    @classmethod
    @abstractmethod
    def create(cls, markets: list[MarketMap], budget_fraction: float) -> VenueAdapter:
        """Build the adapter with its own rate-limited UpstreamClient."""

    def set_markets(self, markets: list[MarketMap]) -> None:
        """Markets to quote, after discovery. Keeps only those the venue lists."""
        self.markets = [m for m in markets if self.native_symbol(m)]

    async def start(self, budget_fraction: float) -> None:  # noqa: B027 (optional hook)
        """Optional startup work (read rate limits, contract sizes). Failures are tolerated."""

    @staticmethod
    @abstractmethod
    def native_symbol(market: MarketMap) -> str | None:
        """The venue's identifier for a mapped market, or None when the venue does not list it."""

    @abstractmethod
    async def list_markets(self) -> list[ListedMarket]:
        """Every perpetual market the venue lists (from the venue's own market list)."""

    @abstractmethod
    async def fetch_quotes(self) -> dict[str, Quote]:
        """Live quotes keyed by normalized market identifier."""

    @abstractmethod
    async def fetch_book(self, native_symbol: str) -> Book:
        """Order book in base units for one market."""

    @abstractmethod
    async def fetch_funding_history(
        self, market: MarketMap, start_ms: int, end_ms: int
    ) -> list[FundingPoint]:
        """Settled funding between start_ms and end_ms, oldest first."""

    def market_data(
        self,
        market: MarketMap,
        quote: Quote | None,
        book: Book | None,
        maker_fee: float | None,
        taker_fee: float | None,
        now_ms: int,
    ) -> MarketData:
        return build_market_data(
            self.venue, market.strike, self.native_symbol(market), quote, book,
            maker_fee, taker_fee, now_ms,
        )  # fmt: skip
