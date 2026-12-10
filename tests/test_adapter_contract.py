"""Contract tests: every venue adapter must pass all of these.

Each adapter talks to an httpx MockTransport that serves the saved real responses in
tests/fixtures. A new venue adds one entry to VENUES (a handler and its sample markets);
the tests themselves stay the same.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any

import httpx
import pytest

from app.adapters import registry
from app.adapters.base import TokenBucket, UpstreamClient, UpstreamError
from app.adapters.contract import (
    AVAILABLE,
    NOT_LISTED,
    PERPETUAL,
    STATUSES,
    UNAVAILABLE,
    ListedMarket,
    MarketData,
    VenueAdapter,
)
from app.config import ALL_VENUES, HYPERLIQUID, OKX, STALE_AFTER_MS, STRIKE, SYMBOL_MAP, Settings
from app.models import Book, Funding, Quote
from tests.conftest import load

NOW = 1_792_596_600_000


# --- one mock upstream per venue, serving the saved fixtures ----------------------------------
def strike_handler(req: httpx.Request) -> httpx.Response:
    path = req.url.path
    files = {
        "/price/v2/exchangeInfo": "strike_exchangeInfo.json",
        "/price/v2/premiumIndex": "strike_premiumIndex.json",
        "/price/v2/ticker/24hr": "strike_ticker24hr.json",
        "/price/v2/depth": "strike_depth_BTC-USD.json",
        "/stat/v1/stats/coin/history/funding": "strike_funding_history_BTC-USD.json",
    }
    return httpx.Response(200, json=load(files[path]))


def hl_handler(req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    dex = body.get("dex")
    if body["type"] in ("meta", "metaAndAssetCtxs"):
        data = load(f"hl_metaAndAssetCtxs{'_' + dex if dex else ''}.json")
        return httpx.Response(200, json=data[0] if body["type"] == "meta" else data)
    if body["type"] == "l2Book":
        return httpx.Response(200, json=load("hl_l2Book_BTC.json"))
    if body["type"] == "fundingHistory":
        lo, hi = body["startTime"], body.get("endTime", 10**15)  # the API honors both bounds
        rows = [r for r in load("hl_fundingHistory_BTC.json") if lo <= r["time"] <= hi]
        return httpx.Response(200, json=rows[:500])
    return httpx.Response(400, json={"error": "unknown"})


def okx_handler(req: httpx.Request) -> httpx.Response:
    path = req.url.path
    files = {
        "/api/v5/public/instruments": "okx_instruments_SWAP_all.json",
        "/api/v5/public/funding-rate": "okx_funding_rate_ANY.json",
        "/api/v5/public/mark-price": "okx_markprice_SWAP.json",
        "/api/v5/market/tickers": "okx_tickers_SWAP.json",
        "/api/v5/market/books": "okx_books_BTC.json",
    }
    if path == "/api/v5/public/funding-rate-history":
        if req.url.params.get("after"):
            return httpx.Response(200, json={"code": "0", "data": []})
        return httpx.Response(200, json=load("okx_funding_history_BTC.json"))
    return httpx.Response(200, json=load(files[path]))


def failing_handler(req: httpx.Request) -> httpx.Response:
    return httpx.Response(503, text="unavailable")


@dataclass
class VenueCase:
    venue: str
    handler: Any
    book_market: str  # a Strike-style market whose book fixture exists
    history_file: str


VENUES = [
    VenueCase(STRIKE, strike_handler, "BTC-USD", "strike_funding_history_BTC-USD.json"),
    VenueCase(HYPERLIQUID, hl_handler, "BTC-USD", "hl_fundingHistory_BTC.json"),
    VenueCase(OKX, okx_handler, "BTC-USD", "okx_funding_history_BTC.json"),
]
IDS = [c.venue for c in VENUES]


async def _no_sleep(_s: float) -> None:
    return None


def make_adapter(case: VenueCase, handler=None) -> VenueAdapter:
    cls = registry.ADAPTERS[case.venue]
    adapter = cls.create(list(SYMBOL_MAP.values()), 0.5)
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler or case.handler))
    adapter.client = UpstreamClient(
        case.venue, TokenBucket(1e9, 1e9), http, max_attempts=1, sleep=_no_sleep
    )
    return adapter


# --- registry --------------------------------------------------------------------------------
def test_every_venue_has_exactly_one_registered_adapter():
    assert set(registry.ADAPTERS) == set(ALL_VENUES) == {c.venue for c in VENUES}
    for venue, cls in registry.ADAPTERS.items():
        assert issubclass(cls, VenueAdapter) and cls.venue == venue


# --- list_markets ----------------------------------------------------------------------------
@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_list_markets_returns_typed_perpetuals(case):
    listed = await make_adapter(case).list_markets()
    assert listed, "a venue that answered must list markets"
    natives = [m.native_symbol for m in listed]
    assert len(natives) == len(set(natives)), "native identifiers are unique"
    for m in listed:
        assert isinstance(m, ListedMarket) and m.venue == case.venue
        assert m.contract_type == PERPETUAL
        for f in (m.native_symbol, m.base, m.quote, m.settle):
            assert isinstance(f, str) and f, m
        assert isinstance(m.linear, bool) and isinstance(m.active, bool)


@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_every_mapped_market_is_in_the_venue_listing(case):
    listed = {m.native_symbol for m in await make_adapter(case).list_markets()}
    cls = registry.ADAPTERS[case.venue]
    mapped = {cls.native_symbol(m) for m in SYMBOL_MAP.values()} - {None}
    assert mapped and mapped <= listed, sorted(mapped - listed)


@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_list_markets_raises_on_failure_never_returns_empty(case):
    with pytest.raises(UpstreamError):
        await make_adapter(case, failing_handler).list_markets()


# --- quotes, books, history ------------------------------------------------------------------
@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_quotes_are_keyed_by_normalized_market_and_carry_native_ids(case):
    adapter = make_adapter(case)
    quotes = await adapter.fetch_quotes()
    assert quotes
    for market, q in quotes.items():
        assert isinstance(q, Quote) and q.venue == case.venue and q.symbol == market
        assert market in SYMBOL_MAP
        assert q.native_symbol == adapter.native_symbol(SYMBOL_MAP[market])
        assert isinstance(q.source_ts_ms, int) and q.source_ts_ms > 0
        assert isinstance(q.fetch_ts_ms, int) and q.fetch_ts_ms > 0
        if q.funding is not None:
            assert q.funding.interval_hours > 0
            assert q.funding.rate_per_hour == pytest.approx(
                q.funding.rate_per_interval / q.funding.interval_hours
            )
        assert q.mark_price is None or q.mark_price > 0


@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_fetch_quotes_raises_on_failure_never_returns_empty(case):
    with pytest.raises(UpstreamError):
        await make_adapter(case, failing_handler).fetch_quotes()


@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_book_is_sorted_positive_and_uncrossed(case):
    adapter = make_adapter(case)
    native = adapter.native_symbol(SYMBOL_MAP[case.book_market])
    book = await adapter.fetch_book(native)
    assert isinstance(book, Book) and book.bids and book.asks
    assert all(p > 0 and q > 0 for p, q in book.bids + book.asks)
    assert [p for p, _ in book.bids] == sorted((p for p, _ in book.bids), reverse=True)
    assert [p for p, _ in book.asks] == sorted(p for p, _ in book.asks)
    assert book.bids[0][0] < book.asks[0][0]


@pytest.mark.parametrize("case", VENUES, ids=IDS)
async def test_funding_history_is_sorted_within_window_with_positive_intervals(case):
    adapter = make_adapter(case)
    pts = await adapter.fetch_funding_history(SYMBOL_MAP[case.book_market], 0, 10**15)
    assert pts
    ts = [p.ts_ms for p in pts]
    assert ts == sorted(ts) and len(ts) == len(set(ts))
    assert all(p.interval_hours > 0 for p in pts)
    lo, hi = ts[len(ts) // 3], ts[2 * len(ts) // 3]
    sub = await make_adapter(case).fetch_funding_history(SYMBOL_MAP[case.book_market], lo, hi)
    assert sub and all(lo <= p.ts_ms <= hi for p in sub)


# --- the MarketData contract and its three states ---------------------------------------------
def _quote(venue: str, market: str, native: str, funding: Funding | None, age_ms: int) -> Quote:
    return Quote(venue, market, native, 100.0, None, funding, None, NOW - age_ms, NOW - age_ms)


def _fees(venue: str):
    s = Settings()
    return s.fees[venue]["maker"], s.fees[venue]["taker"]


@pytest.mark.parametrize("case", VENUES, ids=IDS)
def test_market_data_available_converts_funding_to_per_hour(case):
    adapter = make_adapter(case)
    m = SYMBOL_MAP[case.book_market]
    native = adapter.native_symbol(m)
    q = _quote(case.venue, m.strike, native, Funding(0.0008, 8.0), 10_000)
    book = Book(((99.0, 2.0), (98.0, 1.0)), ((101.0, 1.0),), NOW, NOW)
    d = adapter.market_data(m, q, book, *_fees(case.venue), NOW)
    assert isinstance(d, MarketData) and d.status == AVAILABLE and d.status in STATUSES
    assert (d.venue, d.market, d.native_symbol) == (case.venue, "BTC-USD", native)
    assert d.funding_rate == 0.0008 and d.funding_interval_hours == 8.0
    assert d.funding_rate_per_hour == pytest.approx(0.0001)
    assert d.maker_fee == _fees(case.venue)[0] and d.taker_fee == _fees(case.venue)[1]
    assert d.bid_depth_usd == pytest.approx(99 * 2 + 98) and d.ask_depth_usd == pytest.approx(101)
    assert d.staleness_ms == 10_000 and d.stale is False
    assert d.source_ts_ms == NOW - 10_000 and d.retrieved_ts_ms == NOW - 10_000


@pytest.mark.parametrize("case", VENUES, ids=IDS)
def test_market_data_missing_values_are_none_never_zero(case):
    adapter = make_adapter(case)
    m = SYMBOL_MAP[case.book_market]
    q = _quote(case.venue, m.strike, adapter.native_symbol(m), None, 1_000)
    d = adapter.market_data(m, q, None, None, None, NOW)
    assert d.status == AVAILABLE
    for f in ("funding_rate", "funding_interval_hours", "funding_rate_per_hour", "maker_fee",
              "taker_fee", "bid_depth_usd", "ask_depth_usd"):  # fmt: skip
        assert getattr(d, f) is None, f
    zero = adapter.market_data(m, replace(q, funding=Funding(0.0, 1.0)), None, None, None, NOW)
    assert zero.funding_rate == 0.0 and zero.funding_rate_per_hour == 0.0


@pytest.mark.parametrize("case", VENUES, ids=IDS)
def test_market_data_fetch_failure_is_unavailable_not_not_listed(case):
    adapter = make_adapter(case)
    m = SYMBOL_MAP[case.book_market]
    failed = adapter.market_data(m, None, None, *_fees(case.venue), NOW)
    assert failed.status == UNAVAILABLE and failed.native_symbol is not None
    assert failed.stale is True and failed.funding_rate is None
    old = _quote(case.venue, m.strike, adapter.native_symbol(m), Funding(1e-5, 1.0),
                 STALE_AFTER_MS + 1)  # fmt: skip
    stale = adapter.market_data(m, old, None, *_fees(case.venue), NOW)
    assert stale.status == UNAVAILABLE and stale.stale and stale.funding_rate == 1e-5


def test_market_data_not_listed_only_when_the_venue_does_not_list_it():
    nas = SYMBOL_MAP["NAS100-USD"]  # OKX only in the symbol map
    hl = make_adapter(VENUES[1])
    d = hl.market_data(nas, None, None, 0.0001, 0.0004, NOW)
    assert d.status == NOT_LISTED and d.native_symbol is None and d.stale is False
    assert d.funding_rate is None and d.taker_fee is None
    okx = make_adapter(VENUES[2])
    assert okx.market_data(nas, None, None, 0.0002, 0.0005, NOW).status == UNAVAILABLE
