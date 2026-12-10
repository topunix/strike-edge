"""Market discovery: Strike's listing matched against each venue's listing."""

from __future__ import annotations

import pytest

from app import discovery as d
from app.adapters import hyperliquid as hl
from app.adapters import okx, strike
from app.adapters.base import UpstreamError
from app.adapters.contract import PERPETUAL, ListedMarket
from app.config import HYPERLIQUID, OKX, STRIKE, SYMBOL_MAP
from tests.conftest import load

NOW = 1_792_596_600_000


def fixture_listings():
    s = strike.parse_markets(load("strike_exchangeInfo.json"))
    h = hl.parse_markets(load("hl_metaAndAssetCtxs.json"), None) + hl.parse_markets(
        load("hl_metaAndAssetCtxs_xyz.json"), "xyz"
    )
    o = okx.parse_markets(load("okx_instruments_SWAP_all.json"))
    return s, {HYPERLIQUID: h, OKX: o}


def lm(venue, native, base, quote="USDT", settle="USDT", linear=True, group=None, active=True):
    return ListedMarket(venue, native, base, quote, settle, PERPETUAL, linear, group, active)


def strike_lm(base, quote="USD", active=True, contract=PERPETUAL):
    return ListedMarket(STRIKE, f"{base}-USD", base, quote, quote, contract, True, None, active)


# --- the real fixture listings reproduce the last-known map exactly ---------------------------
def test_discovery_on_fixture_listings_reproduces_the_last_known_map():
    s, others = fixture_listings()
    out = d.discover(s, others, {}, NOW)
    assert out.source == "discovered" and not out.venue_errors and not out.skipped
    assert list(out.markets) == list(SYMBOL_MAP)
    for sym, m in SYMBOL_MAP.items():
        got = out.markets[sym]
        assert (got.hl_coin, got.okx_inst, got.unresolved) == (m.hl_coin, m.okx_inst, m.unresolved)
        assert (got.note, got.ticker_only, got.asset_class) == (
            m.note,
            m.ticker_only,
            m.asset_class,
        )


# --- a match ------------------------------------------------------------------------------------
def test_match_uses_linear_stablecoin_perp_and_ignores_inverse_and_lookalikes():
    others = {
        HYPERLIQUID: [lm(HYPERLIQUID, "DOGE", "DOGE", "USD", "USDC"),
                      lm(HYPERLIQUID, "xyz:DOGEX", "DOGEX", "USD", "USDC", group="xyz")],
        OKX: [lm(OKX, "DOGE-USD-SWAP", "DOGE", "USD", "DOGE", linear=False),
              lm(OKX, "DOGE-USDT-SWAP", "DOGE", group="1")],
    }  # fmt: skip
    out = d.discover([strike_lm("DOGE")], others, {}, NOW)
    m = out.markets["DOGE-USD"]
    assert (m.hl_coin, m.okx_inst) == ("DOGE", "DOGE-USDT-SWAP")
    assert out.matches["DOGE-USD"][OKX].status == d.MATCHED
    assert not m.unreviewed and not m.ticker_only and m.asset_class == "crypto"


def test_venue_specific_naming_comes_from_the_alias_table_not_suffix_stripping():
    others = {
        HYPERLIQUID: [lm(HYPERLIQUID, "xyz:GOLD", "GOLD", "USD", "USDC", group="xyz"),
                      lm(HYPERLIQUID, "xyz:XAU", "XAU", "USD", "USDC", group="abc")],
        OKX: [lm(OKX, "XAU-USDT-SWAP", "XAU", group="4")],
    }  # fmt: skip
    out = d.discover([strike_lm("XAU"), strike_lm("LIT")], others, {}, NOW)
    assert out.markets["XAU-USD"].hl_coin == "xyz:GOLD"
    lit = {HYPERLIQUID: [lm(HYPERLIQUID, "xyz:LITE", "LITE", "USD", "USDC", group="xyz")]}
    assert d.match_venue("LIT", HYPERLIQUID, lit[HYPERLIQUID]).status == d.NOT_LISTED


def test_usdt_settled_swap_preferred_over_usdc_twin_on_the_same_underlying():
    listing = [lm(OKX, "BTC-USDC-SWAP", "BTC", "USDC", "USDC", group="1"),
               lm(OKX, "BTC-USDT-SWAP", "BTC", group="1")]  # fmt: skip
    vm = d.match_venue("BTC", OKX, listing)
    assert (vm.status, vm.native_symbol) == (d.MATCHED, "BTC-USDT-SWAP")


# --- a market not listed on a venue ---------------------------------------------------------
def test_market_not_listed_on_a_venue_is_not_listed_and_has_no_native_id():
    others = {HYPERLIQUID: [], OKX: [lm(OKX, "NIGHT-USDT-SWAP", "NIGHT", group="1")]}
    out = d.discover([strike_lm("NIGHT")], others, {}, NOW)
    vm = out.matches["NIGHT-USD"][HYPERLIQUID]
    assert vm.status == d.NOT_LISTED and d.DATA_STATE[vm.status] == "not_listed"
    assert out.markets["NIGHT-USD"].hl_coin is None
    assert out.markets["NIGHT-USD"].unresolved == ()


def test_inverse_only_or_inactive_listing_counts_as_not_listed():
    listing = [lm(OKX, "SUI-USD-SWAP", "SUI", "USD", "SUI", linear=False),
               lm(OKX, "SUI-USDT-SWAP", "SUI", active=False)]  # fmt: skip
    assert d.match_venue("SUI", OKX, listing).status == d.NOT_LISTED


def test_reviewed_non_match_is_not_listed_with_its_reason():
    listing = [lm(HYPERLIQUID, "xyz:XYZ100", "XYZ100", "USD", "USDC", group="xyz")]
    vm = d.match_venue("NAS100", HYPERLIQUID, listing)
    assert vm.status == d.NOT_LISTED and "own index" in vm.reason


# --- a failed fetch -----------------------------------------------------------------------------
def test_failed_venue_listing_is_never_reported_as_not_listed():
    s, others = fixture_listings()
    others[HYPERLIQUID] = UpstreamError("HTTP 503")
    new = s + [strike_lm("DOGE")]
    out = d.discover(new, others, SYMBOL_MAP, NOW)
    assert "UpstreamError" in out.venue_errors[HYPERLIQUID]
    btc = out.matches["BTC-USD"][HYPERLIQUID]
    assert (
        btc.status == d.MATCHED and btc.native_symbol == "BTC" and "last successful" in btc.reason
    )
    doge = out.matches["DOGE-USD"][HYPERLIQUID]
    assert doge.status == d.LISTING_FAILED and d.DATA_STATE[doge.status] == "unavailable"
    assert out.markets["DOGE-USD"].hl_coin is None
    assert (HYPERLIQUID, d.LISTING_FAILED) in out.markets["DOGE-USD"].unresolved
    nas = out.matches["NAS100-USD"][HYPERLIQUID]  # not listed last time, unknown now
    assert nas.status == d.LISTING_FAILED


def test_failed_strike_listing_keeps_the_previous_map():
    _, others = fixture_listings()
    out = d.discover(UpstreamError("timeout"), others, SYMBOL_MAP, NOW)
    assert out.source == "last_known" and "timeout" in out.venue_errors[STRIKE]
    assert list(out.markets) == list(SYMBOL_MAP)
    assert out.matches["SKHYNIX-USD"][HYPERLIQUID].status == d.AMBIGUOUS


# --- an ambiguous symbol ------------------------------------------------------------------------
def test_ambiguous_symbol_is_reported_with_candidates_not_guessed():
    s, others = fixture_listings()
    out = d.discover(s, others, {}, NOW)
    vm = out.matches["SKHYNIX-USD"][HYPERLIQUID]
    assert vm.status == d.AMBIGUOUS and vm.candidates == ("xyz:SKHX", "xyz:SKHY")
    assert out.markets["SKHYNIX-USD"].hl_coin is None
    assert ("SKHYNIX-USD", vm) in out.ambiguous()


def test_two_listings_on_the_same_dex_and_settlement_are_ambiguous():
    listing = [lm(OKX, "ANT-USDT-SWAP", "ANT", group="3"),
               lm(OKX, "ANT-USDT-SWAP-2", "ANT", group="1")]  # fmt: skip
    vm = d.match_venue("ANT", OKX, listing)
    assert vm.status == d.AMBIGUOUS and len(vm.candidates) == 2 and vm.native_symbol is None


def test_unreviewed_market_on_both_hyperliquid_dexes_is_ambiguous():
    listing = [lm(HYPERLIQUID, "NEWT", "NEWT", "USD", "USDC"),
               lm(HYPERLIQUID, "xyz:NEWT", "NEWT", "USD", "USDC", group="xyz")]  # fmt: skip
    vm = d.match_venue("NEWT", HYPERLIQUID, listing)
    assert vm.status == d.AMBIGUOUS and vm.candidates == ("NEWT", "xyz:NEWT")


def test_contract_size_variant_is_ambiguous_not_a_match():
    listing = [lm(HYPERLIQUID, "kPEPE", "kPEPE", "USD", "USDC")]
    vm = d.match_venue("PEPE", HYPERLIQUID, listing)
    assert vm.status == d.AMBIGUOUS and vm.candidates == ("kPEPE",)


# --- Strike side and review flags ----------------------------------------------------------------
def test_strike_markets_that_are_not_usd_perps_or_not_trading_are_skipped_and_reported():
    out = d.discover(
        [strike_lm("BTC"), strike_lm("OLD", active=False), strike_lm("EUR", quote="EUR"),
         strike_lm("FUT", contract="quarterly")],
        {HYPERLIQUID: [], OKX: []}, {}, NOW,
    )  # fmt: skip
    assert list(out.markets) == ["BTC-USD"]
    assert dict(out.skipped) == {
        "OLD-USD": "not trading",
        "EUR-USD": "quote currency EUR",
        "FUT-USD": "contract type quarterly",
    }


def test_unreviewed_match_is_a_ticker_only_match_with_a_venue_derived_asset_class():
    others = {
        HYPERLIQUID: [lm(HYPERLIQUID, "xyz:ANT", "ANT", "USD", "USDC", group="xyz")],
        OKX: [lm(OKX, "QQQ-USDT-SWAP", "QQQ", group="3")],
    }
    out = d.discover([strike_lm("ANT"), strike_lm("QQQ"), strike_lm("SOLO")], others, {}, NOW)
    ant, qqq, solo = (out.markets[f"{b}-USD"] for b in ("ANT", "QQQ", "SOLO"))
    assert ant.hl_coin == "xyz:ANT" and ant.unreviewed and ant.ticker_only
    assert "not been reviewed" in ant.note and ant.asset_class == "unknown"
    assert qqq.asset_class == "us_equity" and qqq.ticker_only
    assert solo.unreviewed and not solo.ticker_only  # nothing to compare against


@pytest.mark.parametrize(
    "base", ["AAVE", "AMD", "DOGE", "ENA", "INTC", "LIT", "MSTR", "SUI", "UNI"]
)
def test_markets_reviewed_in_this_change_are_not_ticker_only(base):
    others = {
        HYPERLIQUID: [lm(HYPERLIQUID, base, base, "USD", "USDC"),
                      lm(HYPERLIQUID, f"xyz:{base}", base, "USD", "USDC", group="xyz")],
        OKX: [lm(OKX, f"{base}-USDT-SWAP", base, group="1")],
    }  # fmt: skip
    m = d.discover([strike_lm(base)], others, {}, NOW).markets[f"{base}-USD"]
    assert not m.unreviewed and not m.ticker_only and m.hl_coin and m.okx_inst
