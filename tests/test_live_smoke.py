"""Live smoke test against the real upstream APIs. Skipped unless --live or RUN_LIVE=1."""

import pytest

from app import calc
from app.adapters import hyperliquid as hl
from app.adapters import okx
from app.adapters.base import UpstreamClient
from app.adapters.hyperliquid import HyperliquidAdapter
from app.adapters.okx import OkxAdapter
from app.adapters.strike import StrikeAdapter
from app.config import HYPERLIQUID, OKX, STRIKE, SYMBOL_MAP
from app.discovery import MATCHED, discover

pytestmark = pytest.mark.live


async def test_live_quotes_books_and_price_sanity():
    markets = list(SYMBOL_MAP.values())
    sc = UpstreamClient(STRIKE, StrikeAdapter.make_bucket())
    hc = UpstreamClient("hyperliquid", hl.make_bucket())
    oc = UpstreamClient("okx", okx.make_bucket(), endpoint_buckets=okx.make_buckets())
    try:
        s, h, o = StrikeAdapter(sc), HyperliquidAdapter(hc, markets), OkxAdapter(oc, markets)
        assert await s.load_rate_limits() == 2400
        sq, hq, oq = await s.fetch_quotes(), await h.fetch_quotes(), await o.fetch_quotes()
        # Counts come from the live listing, not a typed number: Strike adds markets over time.
        assert len(sq) >= len(markets) and len(hq) >= 25 and len(oq) >= 28
        for sym, q in hq.items():
            ratio = q.mark_price / sq[sym].mark_price
            assert 0.97 < ratio < 1.03, f"{sym} contract mismatch vs Strike: {ratio}"
        for sym, q in oq.items():
            ratio = q.mark_price / sq[sym].mark_price
            assert 0.97 < ratio < 1.03, f"{sym} OKX mismatch vs Strike: {ratio}"
        sb = await s.fetch_book("BTC-USD")
        hb = await h.fetch_book("BTC")
        ob = await o.fetch_book("BTC-USDT-SWAP")
        for b in (sb, hb, ob):
            f = calc.estimate_fills(b.bids, b.asks, 10_000)
            assert f.sufficient and f.buy_slippage_frac < 0.01
    finally:
        for c in (sc, hc, oc):
            await c.aclose()


async def test_live_discovery_keeps_every_reviewed_match():
    """Live discovery finds every last-known market with the same native ids, and every
    discovered market has a live Strike quote. New markets are allowed; lost matches are not."""
    sc = UpstreamClient(STRIKE, StrikeAdapter.make_bucket())
    hc = UpstreamClient("hyperliquid", hl.make_bucket())
    oc = UpstreamClient("okx", okx.make_bucket(), endpoint_buckets=okx.make_buckets())
    try:
        s = StrikeAdapter(sc)
        h = HyperliquidAdapter(hc, list(SYMBOL_MAP.values()))
        o = OkxAdapter(oc, list(SYMBOL_MAP.values()))
        listings = {HYPERLIQUID: await h.list_markets(), OKX: await o.list_markets()}
        d = discover(await s.list_markets(), listings, SYMBOL_MAP, now_ms=0)
        assert d.source == "discovered" and not d.venue_errors
        for sym, m in SYMBOL_MAP.items():
            assert sym in d.markets, f"{sym} no longer discovered"
            got = d.markets[sym]
            assert (got.hl_coin, got.okx_inst) == (m.hl_coin, m.okx_inst), sym
        assert all(by_v[STRIKE].status == MATCHED for by_v in d.matches.values())
        quotes = await s.fetch_quotes()
        assert set(d.markets) <= set(quotes)
    finally:
        for c in (sc, hc, oc):
            await c.aclose()
