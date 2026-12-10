"""Phase 4: the action-first block "Where Strike is cheapest right now".

It must come from the engine's holding-cost result (no second ranking), follow the user's size,
period, side and fees, say plainly when Strike wins nothing, and never count a tie or an
uncontested market as a win.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import FEES, HYPERLIQUID, OKX, STRIKE, Settings
from app.web import Controls, cheapest_now
from tests.test_api import make_app

HEAD = "Where Strike is cheapest right now"


def block(html: str) -> str:
    return html.split('<section class="cheapest"')[1].split("\n</section>")[0]


def shown(html: str) -> list[str]:
    return re.findall(r'<div class="c-market"><strong>([A-Z0-9]+)</strong>', block(html))


def engine_wins(app, side="long", notional=10_000, hours=168, fee="taker") -> set[str]:
    """Independent check straight from the engine: Strike strictly cheapest, two usable venues."""
    eng = app.state.ctx.engine
    out = set()
    for m in eng.markets.values():
        if not eng.competitors(m) or m.ticker_only:
            continue
        res = eng.holding_cost(m, side, notional, hours, fee)
        costs = {v.venue: v.cost.total_cost_usd for v in res.venues if v.rankable}
        if len(costs) < 2 or STRIKE not in costs:
            continue
        if all(costs[STRIKE] < x for v, x in costs.items() if v != STRIKE):
            out.add(m.base)
    return out


def test_block_is_the_first_thing_after_the_title():
    app, _, _ = make_app()
    html = TestClient(app).get("/").text
    i = html.index(HEAD)
    assert html.index("<h1>") < i < html.index('class="controls"') < html.index('class="tabs"')
    if 'class="headline"' in html:
        assert i < html.index('class="headline"')


def test_wins_are_exactly_the_engine_result():
    app, _, _ = make_app()
    c = TestClient(app)
    for side in ("long", "short"):
        html = c.get(f"/?side={side}").text
        want = engine_wins(app, side)
        n = re.search(r"Strike (\d+), Hyperliquid (\d+), OKX (\d+)", block(html))
        assert int(n.group(1)) == len(want)
        assert set(shown(html)) <= want and len(shown(html)) == min(6, len(want))


def test_rows_are_sorted_by_saving_over_the_next_cheapest_venue():
    app, _, _ = make_app()
    html = TestClient(app).get("/").text
    saves = re.findall(r'Strike saves</span><span class="num">\$([0-9,.]+)', block(html))
    vals = [float(s.replace(",", "")) for s in saves]
    assert vals == sorted(vals, reverse=True) and vals


def test_settings_from_the_url_drive_the_block_and_survive():
    app, _, _ = make_app()
    q = "notional=50000&hours=24&fee=maker&side=short&tab=hold"
    html = TestClient(app).get(f"/?{q}").text
    assert "A $50,000 short held 1 day, maker fees" in block(html)
    want = engine_wins(app, "short", 50_000, 24, "maker")
    assert set(shown(html)) <= want
    # the tab and the controls keep the same state
    assert f'href="/?{q.replace("&", "&amp;")}"' in block(html)
    assert 'value="50000"' in html and 'value="24"' in html
    assert '<option value="maker" selected' in html
    assert 'aria-current="page">Cheapest to hold' in html


def test_open_on_strike_links_to_the_market_with_no_referral_or_builder_code():
    app, _, _ = make_app()
    ctx = app.state.ctx
    ctx.settings = Settings(strike_referral_code="REFCODE")
    html = TestClient(app).get("/").text
    links = re.findall(r'href="([^"]+)" rel="noopener" target="_blank">Open on Strike', html)
    assert links and len(links) == len(shown(html))
    for base, url in zip(shown(html), links, strict=True):
        assert url == f"https://v2.strikefinance.org/trade/{base.lower()}"
    # the existing "Trade on Strike" buttons keep their current behavior
    full = TestClient(app).get("/?tab=hold").text
    assert "referral/accept?code=REFCODE" in full


def test_market_url_is_fixed_host_and_quoted():
    s = Settings()
    assert s.market_url("BTC") == "https://v2.strikefinance.org/trade/btc"
    assert s.market_url("A/B?x") == "https://v2.strikefinance.org/trade/a%2Fb%3Fx"


def test_when_strike_wins_nothing_it_says_so_and_shows_the_best_venue():
    fees = {k: dict(v) for k, v in FEES.items()}
    fees[STRIKE] = {"taker": 0.05, "maker": 0.05}  # 5% per fill: Strike can win nothing
    app, _, _ = make_app()
    ctx = app.state.ctx
    ctx.settings = Settings(fees=fees)
    ctx.engine.settings = ctx.settings
    html = TestClient(app).get("/").text
    b = block(html)
    assert "Right now Strike is not the cheapest venue for any long at this size and period." in b
    assert "Open on Strike" not in b and "Strike 0," in b
    assert re.search(r"Cheapest venue</span>(Hyperliquid|OKX), ", b)
    # the full comparison is still on the page
    assert 'class="tabs"' in html and "Two-leg opportunities" in html


def test_switch_tab_has_no_block():
    app, _, _ = make_app()
    assert HEAD not in TestClient(app).get("/?tab=switch").text


def test_no_comparable_data_says_so():
    app, state, _ = make_app()
    for v in (HYPERLIQUID, OKX):
        state.quotes[v].clear()
    b = block(TestClient(app).get("/").text)
    assert "nothing to compare" in b and "Open on Strike" not in b


# --- the counting rules, on a stub engine ------------------------------------------------------
def stub(costs_by_market, ticker_only=()):
    """A context whose engine returns the given per-venue costs (None: not rankable)."""
    markets = {
        f"{b}-USD": SimpleNamespace(strike=f"{b}-USD", base=b, ticker_only=b in ticker_only)
        for b in costs_by_market
    }

    def holding_cost(m, side, notional, hours, fee):
        costs = costs_by_market[m.base]
        rows = [
            SimpleNamespace(
                venue=v, rankable=x is not None, confidence="High",
                cost=SimpleNamespace(total_cost_usd=x),
            )
            for v, x in costs.items()
        ]  # fmt: skip
        known = {v: x for v, x in costs.items() if x is not None}
        best = min(known.items(), key=lambda kv: kv[1]) if known else None
        return SimpleNamespace(venues=rows, best=best, market_open=True, closed_reason=None)

    eng = SimpleNamespace(
        markets=markets, competitors=lambda m: [HYPERLIQUID, OKX], holding_cost=holding_cost
    )
    return SimpleNamespace(engine=eng, settings=Settings())


C = Controls(notional=10_000, hours=168, fee="taker", side="long", tab="opps", unverified=False)


def test_a_tie_is_nobody_s_win():
    ctx = stub({"AAA": {STRIKE: 5.0, HYPERLIQUID: 5.0, OKX: 9.0}})
    r = cheapest_now(ctx, C)
    assert r["n_wins"] == 0 and r["ties"] == 1 and r["compared"] == 1
    assert sum(r["by_venue"].values()) == 0


def test_strike_alone_with_data_is_not_a_win():
    ctx = stub({"AAA": {STRIKE: 1.0, HYPERLIQUID: None, OKX: None}})
    r = cheapest_now(ctx, C)
    assert r["n_wins"] == 0 and r["compared"] == 0


def test_margin_is_against_the_next_cheapest_not_the_worst():
    ctx = stub({"AAA": {STRIKE: 1.0, HYPERLIQUID: 3.0, OKX: 10.0}})
    w = cheapest_now(ctx, C)["wins"][0]
    assert (w["rival"], w["rival_cost"], w["margin"]) == (HYPERLIQUID, 3.0, 2.0)
    assert w["url"] == "https://v2.strikefinance.org/trade/aaa"


def test_losses_are_counted_for_the_winning_venue():
    ctx = stub(
        {
            "AAA": {STRIKE: 1.0, HYPERLIQUID: 3.0, OKX: 10.0},
            "BBB": {STRIKE: 9.0, HYPERLIQUID: 3.0, OKX: 2.0},
            "CCC": {STRIKE: 9.0, HYPERLIQUID: 1.0, OKX: None},
        }
    )
    r = cheapest_now(ctx, C)
    assert r["by_venue"] == {STRIKE: 1, HYPERLIQUID: 1, OKX: 1} and r["compared"] == 3
    assert [w["market"].base for w in r["elsewhere"]] == ["CCC", "BBB"]  # by margin
    assert all(w["url"] is None for w in r["elsewhere"])


def test_ticker_only_follows_the_unverified_setting():
    costs = {"AAA": {STRIKE: 1.0, HYPERLIQUID: 3.0, OKX: 10.0}}
    assert cheapest_now(stub(costs, ticker_only=("AAA",)), C)["compared"] == 0
    cu = Controls(**{**C.__dict__, "unverified": True})
    assert cheapest_now(stub(costs, ticker_only=("AAA",)), cu)["n_wins"] == 1
