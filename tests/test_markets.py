"""Phase 3: /api/v1/markets, the runtime discovery path, the Only-on-Strike note and computed copy.

Three data states stay distinct end to end: available, not_listed, unavailable. A failed listing
or an ambiguous match must never surface as not_listed.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import discovery as disc
from app import runtime
from app.adapters.base import UpstreamError
from app.adapters.contract import PERPETUAL, ListedMarket
from app.config import HYPERLIQUID, OKX, STRIKE, SYMBOL_MAP, MarketMap
from app.llms import llms_text, ticker_only_line
from app.schemas import MarketsResponse
from tests.test_api import make_app
from tests.test_discovery import fixture_listings


def lm(venue, native, base, quote="USDT", settle="USDT", group=None):
    return ListedMarket(venue, native, base, quote, settle, PERPETUAL, True, group, True)


class FakeAdapter:
    """Stands in for a venue adapter: a fixed listing, or an error it raises."""

    def __init__(self, listing):
        self.listing = listing
        self.markets = None

    async def list_markets(self):
        if isinstance(self.listing, BaseException):
            raise self.listing
        return self.listing

    def set_markets(self, markets):
        self.markets = list(markets)


def fake_adapters(strike=None, hl=None, okx=None):
    s, others = fixture_listings()
    return {
        STRIKE: FakeAdapter(s if strike is None else strike),
        HYPERLIQUID: FakeAdapter(others[HYPERLIQUID] if hl is None else hl),
        OKX: FakeAdapter(others[OKX] if okx is None else okx),
    }


def venue(body, sym, v):
    return next(m for m in body["markets"] if m["symbol"] == sym)["venues"][v]


# --- /api/v1/markets on the last-known map -----------------------------------------------------
def test_markets_endpoint_on_last_known_map_has_schema_and_computed_counts():
    app, _, _ = make_app()
    body = TestClient(app).get("/api/v1/markets").json()
    MarketsResponse.model_validate(body)
    assert body["discovery_source"] == "last_known"
    n = len(SYMBOL_MAP)
    c = body["counts"]
    assert c["strike_markets"] == len(body["markets"]) == n
    assert c["compared"] == sum(m["compared"] for m in body["markets"])
    assert c["strike_only"] == 0 and c["ambiguous"] == 1 and c["listing_failed"] == 0
    btc = venue(body, "BTC-USD", HYPERLIQUID)
    assert btc["status"] == "available" and btc["match"] == "matched" and btc["native_symbol"]
    assert btc["source_ts_ms"]


def test_markets_endpoint_keeps_three_states_distinct():
    app, _, _ = make_app()
    body = TestClient(app).get("/api/v1/markets").json()
    nas = venue(body, "NAS100-USD", HYPERLIQUID)  # reviewed: XYZ100 is a different index
    assert nas["status"] == "not_listed" and nas["match"] == "not_listed" and nas["reason"]
    sk = venue(body, "SKHYNIX-USD", HYPERLIQUID)  # ambiguous: unknown, not missing
    assert sk["status"] == "unavailable" and sk["match"] == "ambiguous" and sk["reason"]
    assert sk["native_symbol"] is None


def test_markets_endpoint_matched_but_no_data_is_unavailable_not_not_listed():
    app, state, _ = make_app()
    state.quotes[OKX].pop("BTC-USD")
    body = TestClient(app).get("/api/v1/markets").json()
    row = venue(body, "BTC-USD", OKX)
    assert row["match"] == "matched" and row["status"] == "unavailable"
    assert row["reason"] == "no data retrieved yet" and row["source_ts_ms"] is None


def test_markets_endpoint_disabled_venue_is_unavailable():
    from app.config import Settings

    app, _, _ = make_app()
    ctx = app.state.ctx
    ctx.settings = Settings(enabled_venues=(STRIKE, OKX))
    ctx.engine.settings = ctx.settings
    body = TestClient(app).get("/api/v1/markets").json()
    row = venue(body, "BTC-USD", HYPERLIQUID)
    assert row["status"] == "unavailable" and "disabled" in row["reason"]


# --- runtime refresh: discovery switches the whole app ----------------------------------------
async def test_refresh_markets_adds_a_new_strike_market_everywhere():
    # The fixture venue listings already carry DOGE (OKX also lists an inverse DOGE-USD-SWAP);
    # only Strike's listing gains it, as happened live.
    s, _ = fixture_listings()
    adapters = fake_adapters(strike=[*s, lm(STRIKE, "DOGE-USD", "DOGE", "USD", "USD")])
    app, _, _ = make_app()
    ctx = app.state.ctx
    d = await runtime.refresh_markets(ctx, adapters)
    assert d.source == "discovered" and not d.venue_errors
    m = ctx.engine.markets["DOGE-USD"]
    assert (m.hl_coin, m.okx_inst, m.ticker_only, m.asset_class) == (
        "DOGE", "DOGE-USDT-SWAP", False, "crypto",
    )  # fmt: skip
    assert len(ctx.engine.markets) == len(SYMBOL_MAP) + 1
    assert all(len(a.markets) == len(SYMBOL_MAP) + 1 for a in adapters.values())
    body = TestClient(app).get("/api/v1/markets").json()
    assert body["discovery_source"] == "discovered"
    assert body["counts"]["strike_markets"] == len(SYMBOL_MAP) + 1
    # no live quote for the new market yet: matched, but unavailable
    doge = venue(body, "DOGE-USD", OKX)
    assert doge["match"] == "matched" and doge["status"] == "unavailable"


async def test_refresh_markets_failed_venue_listing_keeps_matches_and_reports_the_error():
    adapters = fake_adapters(okx=UpstreamError("okx", "503 Service Unavailable"))
    app, _, _ = make_app()
    ctx = app.state.ctx
    d = await runtime.refresh_markets(ctx, adapters)
    assert OKX in d.venue_errors and "503" in d.venue_errors[OKX]
    assert ctx.engine.markets["BTC-USD"].okx_inst == SYMBOL_MAP["BTC-USD"].okx_inst
    body = TestClient(app).get("/api/v1/markets").json()
    assert OKX in body["venue_errors"]
    statuses = {venue(body, m["symbol"], OKX)["status"] for m in body["markets"]}
    assert "not_listed" not in statuses  # a fetch failure is never shown as not listed


async def test_refresh_markets_failed_venue_listing_for_a_new_market_is_listing_failed():
    s, _ = fixture_listings()
    adapters = fake_adapters(
        strike=[*s, lm(STRIKE, "DOGE-USD", "DOGE", "USD", "USD")],
        okx=UpstreamError("okx", "timeout"),
    )
    app, _, _ = make_app()
    d = await runtime.refresh_markets(app.state.ctx, adapters)
    assert d.matches["DOGE-USD"][OKX].status == disc.LISTING_FAILED
    body = TestClient(app).get("/api/v1/markets").json()
    row = venue(body, "DOGE-USD", OKX)
    assert row["match"] == "listing_failed" and row["status"] == "unavailable"
    assert body["counts"]["listing_failed"] >= 1


async def test_refresh_markets_failed_strike_listing_keeps_the_current_map():
    adapters = fake_adapters(strike=UpstreamError("strike", "boom"))
    app, _, _ = make_app()
    ctx = app.state.ctx
    before = dict(ctx.engine.markets)
    d = await runtime.refresh_markets(ctx, adapters)
    assert d.source == "last_known" and STRIKE in d.venue_errors
    assert ctx.engine.markets == before


# --- Only on Strike: unknown matches are not counted as missing --------------------------------
def unresolved_only_app():
    app, _, _ = make_app()
    eng = app.state.ctx.engine
    eng.markets = {
        **eng.markets,
        "NEWX-USD": MarketMap(
            "NEWX-USD", unreviewed=True, unresolved=((HYPERLIQUID, "ambiguous"),)
        ),
        "SOLO-USD": MarketMap("SOLO-USD", unreviewed=True),
    }
    return app


def test_strike_only_skips_markets_with_unresolved_venues():
    app = unresolved_only_app()
    only = {r.market.strike for r in app.state.ctx.engine.strike_only(10_000)}
    assert "SOLO-USD" in only and "NEWX-USD" not in only


def test_only_tab_names_markets_whose_match_is_unknown():
    html = TestClient(unresolved_only_app()).get("/?tab=only").text
    assert "Not listed here because the match is unknown, not missing" in html
    assert "NEWX (Hyperliquid: ambiguous match)" in html
    assert "Every Strike market currently has at least one matched competitor" not in html


def test_only_tab_unchanged_when_nothing_is_unresolved():
    app, _, _ = make_app()
    html = TestClient(app).get("/?tab=only").text
    assert "match is unknown" not in html
    assert "Every Strike market currently has at least one matched competitor" in html


# --- copy is computed, not typed ---------------------------------------------------------------
def test_llms_ticker_only_list_is_computed_from_the_market_list():
    base = ticker_only_line(SYMBOL_MAP.values())
    assert base.startswith("- Ticker-only matches (CXMT, DRAM, MINIMAX, SPCX, UNITREE, ZHIPU)")
    extra = {**SYMBOL_MAP, "ANT-USD": MarketMap("ANT-USD", hl_coin="xyz:ANT", unreviewed=True)}
    assert "(ANT, CXMT, DRAM" in llms_text("http://x", extra.values()).replace("\n  ", " ")
    assert "(none right now)" in ticker_only_line([SYMBOL_MAP["BTC-USD"]])


def test_llms_txt_uses_the_live_engine_markets():
    app = unresolved_only_app()
    t = TestClient(app).get("/llms.txt").text.replace("\n  ", " ")
    assert "NEWX" not in t  # unreviewed with no competitor: not a ticker match at all
    assert "/api/v1/markets" in t


def test_markets_endpoint_in_openapi():
    app, _, _ = make_app()
    assert "/api/v1/markets" in TestClient(app).get("/openapi.json").json()["paths"]
