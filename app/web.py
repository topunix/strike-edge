"""HTML pages: / (dashboard) and /report. Server-rendered; JS only enhances."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app import calc, report
from app.api import Context, ctx_of, iso, switch_data
from app.config import ALL_VENUES, PRESETS_HOURS, STRIKE, TAGLINE
from app.engine import Leg, OpportunityRow

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
router = APIRouter()

VENUE_NAMES = {"strike": "Strike", "hyperliquid": "Hyperliquid", "okx": "OKX"}
REPO_URL = "https://github.com/topunix/strike-edge"
RESTRICTED_URL = "https://www.strikefinance.org/restricted"
TABS = ("opps", "all", "unranked", "hold", "only", "switch")
SWITCH_PRESETS = {"1w": 168.0, "2w": 336.0, "1m": 720.0}
SWITCH_PRESET_LABELS = {"1w": "1 week", "2w": "2 weeks", "1m": "1 month"}
SWITCH_VENUES = ("hyperliquid", "okx")
SAVING_EPS = 0.005  # below half a cent counts as the same cost
PRESET_LABELS = {"1d": "1 day", "1w": "1 week", "1m": "1 month"}


# --- formatting helpers (exposed to templates) --------------------------------------------
def money(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "n/a"
    sign = ("+" if x >= 0 else "-") if signed else ("-" if x < 0 else "")
    a = abs(x)
    return f"{sign}${a:,.2f}" if a < 1000 else f"{sign}${a:,.0f}"


def pct(x: float | None, d: int = 0) -> str:
    return "n/a" if x is None else f"{x * 100:.{d}f}%"


def rate_pct(x: float | None, d: int = 5) -> str:
    """Funding fraction as a percent string (0.0001 -> 0.01000%)."""
    return "n/a" if x is None else f"{x * 100:.{d}f}%"


def num(x: float | None, d: int = 1) -> str:
    return "n/a" if x is None else f"{x:,.{d}f}"


def ago(ms: int | None, now_ms: int) -> str:
    if ms is None:
        return "no data"
    s = max(0, (now_ms - ms) // 1000)
    if s < 90:
        return f"{s}s ago"
    if s < 5400:
        return f"{s // 60}m ago"
    return f"{s // 3600}h ago"


def stamp(ms: int | None) -> str:
    return iso(ms) or "n/a"


def day(ms: int | None) -> str:
    return "n/a" if ms is None else (iso(ms) or "")[:10]


@dataclass
class Controls:
    notional: float
    hours: float
    fee: str
    side: str
    tab: str
    unverified: bool
    symbol: str | None = None  # Move to Strike? tab: the market, e.g. ETH-USD
    from_venue: str | None = None  # Move to Strike? tab: hyperliquid or okx
    auto_pick: bool = False  # Move to Strike? tab opened with no symbol, side or venue in the URL

    def qs(self, **over) -> str:
        d = {
            "notional": f"{self.notional:g}",
            "hours": f"{self.hours:g}",
            "fee": self.fee,
            "side": self.side,
            "tab": self.tab,
        }
        if self.unverified:
            d["unverified"] = "1"
        if self.symbol:
            d["symbol"] = self.symbol
        if self.from_venue:
            d["from"] = self.from_venue
        d.update({k: v for k, v in over.items() if v is not None})
        for k, v in over.items():  # an empty value removes the parameter
            if v == "":
                d.pop(k, None)
        return urlencode(d)

    @property
    def label(self) -> str:
        """ "1 week" for a preset period, else "36h"."""
        k = self.preset_key
        return PRESET_LABELS[k] if k else f"{self.hours:g}h"

    @property
    def preset_key(self) -> str | None:
        for k, h in PRESETS_HOURS.items():
            if abs(h - self.hours) < 1e-9:
                return k
        return None


def parse_controls(request: Request, ctx: Context) -> Controls:
    q = request.query_params

    def f(name: str, default: float, lo: float, hi: float) -> float:
        try:
            v = float(q.get(name, default))
        except (TypeError, ValueError):
            return default
        return v if lo < v <= hi else default

    fee = q.get("fee", "taker")
    side = q.get("side", "long")
    tab = q.get("tab", "opps")
    tab = tab if tab in TABS else "opps"
    # The switch tab keeps a position for 2 weeks unless told otherwise.
    default_hours = SWITCH_PRESETS["2w"] if tab == "switch" else ctx.settings.home_hours
    sym = (q.get("symbol") or "").strip().upper() or None
    frm = q.get("from")
    return Controls(
        notional=f("notional", ctx.settings.default_notional, 0, 100_000_000),
        hours=f("hours", default_hours, 0, 8760),
        fee=fee if fee in ("taker", "maker") else "taker",
        side=side if side in ("long", "short") else "long",
        tab=tab,
        unverified=q.get("unverified") == "1",
        symbol=sym,
        from_venue=frm if frm in SWITCH_VENUES else None,
        auto_pick=tab == "switch" and not any(k in q for k in ("symbol", "side", "from")),
    )


def funding_view(leg: Leg, role: str, notional: float) -> dict:
    """Funding display for one leg: raw per interval, then hourly, then 24h dollars, APR last.

    usd_24h is from the position's point of view: negative means the position pays.
    """
    f = leg.quote.funding if leg.quote else None
    rate = leg.rate_per_hour
    usd = calc.funding_pnl_usd(role, rate, notional, 24)
    return {
        "venue": leg.venue,
        "role": role,
        "raw": None if f is None else f.rate_per_interval,
        "interval_h": None if f is None else f.interval_hours,
        "hourly": rate,
        "usd_24h": usd,
        "apr": calc.annualized_apr(rate),
        "zero": rate == 0,
    }


def venue_pills(ctx: Context) -> list[dict]:
    now = ctx.now_ms()
    out = []
    for v in ALL_VENUES:
        enabled = v in ctx.settings.enabled_venues
        ts, stale = ctx.engine.venue_freshness(v)
        client = ctx.clients.get(v)
        degraded = bool(client and client.degraded)
        if not enabled:
            continue
        status = "degraded" if degraded else "stale" if stale else "ok"
        out.append(
            {
                "name": VENUE_NAMES.get(v, v),
                "status": status,
                "ago": ago(ts, now),
                "iso": stamp(ts),
                "error": ctx.state.last_error.get(v),
            }
        )
    return out


def common(request: Request, ctx: Context, page: str) -> dict:
    return {
        "request": request,
        "page": page,
        "tagline": TAGLINE,
        "pills": venue_pills(ctx),
        "repo_url": REPO_URL,
        "restricted_url": RESTRICTED_URL,
        "trade_url": ctx.settings.trade_url(),
        "money": money,
        "pct": pct,
        "rate_pct": rate_pct,
        "num": num,
        "ago": ago,
        "stamp": stamp,
        "day": day,
        "vn": lambda v: VENUE_NAMES.get(v, v),
        "now_ms": ctx.now_ms(),
        "presets": PRESETS_HOURS,
        "preset_labels": PRESET_LABELS,
    }


HTMX_VARY = {"Vary": "HX-Request, HX-History-Restore-Request"}


def is_partial_request(request: Request) -> bool:
    """htmx swap request: send only the results region. History restores need the full page."""
    h = request.headers
    return h.get("hx-request") == "true" and h.get("hx-history-restore-request") != "true"


# --- pages ------------------------------------------------------------------------------------
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request) -> HTMLResponse:
    ctx = ctx_of(request)
    c = parse_controls(request, ctx)
    eng = ctx.engine
    ranked, excluded = eng.opportunities(
        c.notional, c.hours, c.fee, include_unverified=c.unverified
    )
    verified = [r for r in ranked if r.confidence in ("High", "Medium") and not r.stale]
    top = verified[:5]
    rep = ctx.report()
    hold: list[dict] = []
    hold_hidden = 0
    if c.tab == "hold":
        hold, hold_hidden = hold_rows(ctx, c)
    only = eng.strike_only(c.notional) if c.tab == "only" else []
    only_unresolved = only_unresolved_rows(eng) if c.tab == "only" else []
    sw_ctx = switch_context(ctx, c) if c.tab == "switch" else {}
    cheapest = cheapest_now(ctx, c) if c.tab != "switch" else None
    partial = is_partial_request(request)
    return templates.TemplateResponse(
        request,
        "_results.html" if partial else "index.html",
        {
            "partial": partial,
            **common(request, ctx, "home"),
            "c": c,
            "top": top,
            "ranked": ranked,
            "excluded": excluded,
            "best_net": top[0].two_leg.net_usd if top else None,
            "headline": rep.get("headline"),
            "history_loading": bool(ctx.backfiller and ctx.backfiller.progress.loading),
            "hold": hold,
            "hold_hidden": hold_hidden,
            **sw_ctx,
            "switch_presets": SWITCH_PRESETS,
            "switch_preset_labels": SWITCH_PRESET_LABELS,
            "only": only,
            "only_unresolved": only_unresolved,
            "cheapest": cheapest,
            "n_only": len(eng.strike_only(c.notional)) if c.tab != "only" else len(only),
            "nav_tab": "opps" if c.tab in ("opps", "all", "unranked") else c.tab,
            "funding_view": funding_view,
            "line_items": line_items_for,
            "any_data": any(ctx.state.quotes.values()),
            "tabs": [
                ("opps", "Two-leg opportunities"),
                ("hold", "Cheapest to hold"),
                ("only", "Only on Strike"),
                ("switch", "Move to Strike?"),
            ],  # fmt: skip
        },
        headers=HTMX_VARY,
    )


def switch_scan(ctx: Context, c: Controls) -> list[dict]:
    """Verified market, side and venue combinations where moving to Strike saves money.

    Verified means High or Medium confidence, not ticker-only and not stale. Sorted by the
    estimated saving for the selected period and size, largest first.
    """
    eng = ctx.engine
    out = []
    for m in eng.markets.values():
        if m.ticker_only:
            continue
        for venue in SWITCH_VENUES:
            if venue not in eng.competitors(m):
                continue
            for side in ("long", "short"):
                r = eng.switch(m, side, c.notional, c.hours, c.fee, venue)
                s = r.cost.saving_usd
                if s is None or s <= SAVING_EPS or r.stale or r.confidence == "Low":
                    continue
                out.append(
                    {
                        "market": m,
                        "side": side,
                        "venue": venue,
                        "saving": s,
                        "break_even": r.cost.break_even_hours,
                        "confidence": r.confidence,
                    }
                )
    out.sort(key=lambda x: (-x["saving"], x["market"].strike, x["side"], x["venue"]))
    return out


def switch_context(ctx: Context, c: Controls) -> dict:
    """Template data for the Move to Strike? tab: the selects and the same result as the API."""
    eng = ctx.engine
    scan = switch_scan(ctx, c)
    side, venue, symbol = c.side, c.from_venue or "hyperliquid", c.symbol
    note = None
    if c.auto_pick:
        if scan:
            top = scan[0]
            side, venue, symbol = top["side"], top["venue"], top["market"].strike
            note = "Showing the position where moving to Strike saves the most right now."
        else:
            side, venue, symbol = "long", "hyperliquid", "ETH-USD"
            note = "Right now no verified position saves by moving to Strike."
    sw_markets = [
        m
        for m in eng.markets.values()
        if venue in eng.competitors(m) and (c.unverified or not m.ticker_only)
    ]
    sw_markets.sort(key=lambda m: (FLAGSHIP_ORDER.get(m.strike, 9), m.strike))
    symbols = [m.strike for m in sw_markets]
    if symbol not in symbols:
        symbol = "ETH-USD" if "ETH-USD" in symbols else (symbols[0] if symbols else None)
    sw = None
    if symbol:
        sw = switch_data(ctx, symbol, side, c.notional, venue, c.hours, c.fee)
    hidden = sum(1 for m in eng.markets.values() if m.ticker_only and venue in eng.competitors(m))
    return {
        "sw": sw,
        "sw_markets": sw_markets,
        "sw_symbol": symbol,
        "sw_side": side,
        "sw_venue": venue,
        "sw_auto": c.auto_pick,
        "sw_note": note,
        "sw_top": scan[:5],
        "sw_hidden": 0 if c.unverified else hidden,
        "sw_base": next((m.base for m in sw_markets if m.strike == symbol), ""),
    }


def line_items_for(r: OpportunityRow, c: Controls) -> list[dict]:
    from app.api import line_items

    return [i.model_dump() for i in line_items(r, c.notional, c.fee == "maker")]


def only_unresolved_rows(eng) -> list[dict]:
    """Markets with no matched competitor where some venue's match is unknown.

    They are left out of "Only on Strike" (a venue may well list them) and named here instead,
    with the reason: an ambiguous match or a venue listing that could not be fetched.
    """
    why_text = {"ambiguous": "ambiguous match", "listing_failed": "listing could not be fetched"}
    rows = []
    for m in eng.markets.values():
        if eng.competitors(m) or not eng.unresolved(m):
            continue
        reasons = [
            f"{report.VENUE_LABEL.get(v, v)}: {why_text.get(why, why)}"
            for v, why in eng.unresolved(m)
        ]
        rows.append({"market": m.base, "reasons": "; ".join(reasons)})
    return rows


CHEAPEST_SHOWN = 6  # rows in the "where Strike is cheapest" block; the rest are one click away


def cheapest_now(ctx: Context, c: Controls) -> dict:
    """Where Strike is the cheapest venue to hold the chosen side right now.

    No second ranking: every number is the engine's holding-cost result (the one behind the
    Cheapest to hold tab and /api/v1/holding-cost) for the user's size, period, side and fees.
    A market counts for a venue only when that venue is strictly cheaper than every other venue
    with usable data: ties, and markets where only one venue has usable data, count for nobody.
    Same default filter as Cheapest to hold: ticker-only matches only with `unverified`.
    """
    eng = ctx.engine
    enabled = [v for v in ALL_VENUES if v in ctx.settings.enabled_venues]
    wins: list[dict] = []
    elsewhere: list[dict] = []
    by_venue = dict.fromkeys(enabled, 0)
    ties = compared = 0
    for m in eng.markets.values():
        if not eng.competitors(m) or (m.ticker_only and not c.unverified):
            continue
        res = eng.holding_cost(m, c.side, c.notional, c.hours, c.fee)
        costs = {v.venue: v.cost.total_cost_usd for v in res.venues if v.rankable}
        if res.best is None or len(costs) < 2:
            continue
        compared += 1
        best_v, best_cost = res.best
        if sum(1 for x in costs.values() if x == best_cost) > 1:
            ties += 1
            continue
        rival = calc.best_worst_for_direction({v: x for v, x in costs.items() if v != best_v})[0]
        row = {
            "market": m,
            "venue": best_v,
            "cost": best_cost,
            "rival": rival[0],
            "rival_cost": rival[1],
            "margin": rival[1] - best_cost,
            "conf": next(v.confidence for v in res.venues if v.venue == best_v),
            "open": res.market_open,
            "closed_reason": res.closed_reason,
            "url": ctx.settings.market_url(m.base) if best_v == STRIKE else None,
        }
        by_venue[best_v] = by_venue.get(best_v, 0) + 1
        (wins if best_v == STRIKE else elsewhere).append(row)
    for rows in (wins, elsewhere):
        rows.sort(key=lambda r: (-r["margin"], r["market"].strike))
    return {
        "wins": wins[:CHEAPEST_SHOWN],
        "more": max(0, len(wins) - CHEAPEST_SHOWN),
        "elsewhere": elsewhere[:CHEAPEST_SHOWN],
        "n_wins": len(wins),
        "compared": compared,
        "ties": ties,
        "by_venue": by_venue,
    }


def hold_rows(ctx: Context, c: Controls) -> tuple[list[dict], int]:
    """Rows for the chosen direction with 1d/1w/1m net at the best venue.

    Same default filter as the two-leg ranking: ticker-only matches are left out unless
    `unverified` is set. Returns the rows and how many ticker-only markets were left out.
    """
    eng = ctx.engine
    rows = []
    hidden = 0
    for m in eng.markets.values():
        if not eng.competitors(m):
            continue
        if m.ticker_only and not c.unverified:
            hidden += 1
            continue
        res = eng.holding_cost(m, c.side, c.notional, c.hours, c.fee)
        if res.best is None:
            rows.append({"res": res, "best_nets": None, "conf": None})
            continue
        best_v = res.best[0]
        nets = {}
        for k, h in PRESETS_HOURS.items():
            r2 = eng.holding_cost(m, c.side, c.notional, h, c.fee)
            tot = next((v.cost.total_cost_usd for v in r2.venues if v.venue == best_v), None)
            nets[k] = None if tot is None else -tot
        conf = next(v for v in res.venues if v.venue == best_v)
        rows.append({"res": res, "best_nets": nets, "conf": conf})
    rows.sort(key=lambda r: -(r["res"].gap_usd if r["res"].gap_usd is not None else -1e18))
    return rows, hidden


FLAGSHIP_ORDER = {"BTC-USD": 0, "ETH-USD": 1, "SOL-USD": 2}


@router.get("/report", response_class=HTMLResponse, include_in_schema=False)
def report_page(request: Request) -> HTMLResponse:
    ctx = ctx_of(request)
    rep = ctx.report()
    markets = sorted(
        rep["markets"],
        key=lambda m: (m["ticker_only"], FLAGSHIP_ORDER.get(m["symbol"], 9), m["symbol"]),
    )
    p = ctx.backfiller.progress if ctx.backfiller else None
    has_data = any(m["pairs"] for m in markets)
    return templates.TemplateResponse(
        request,
        "report.html",
        {
            **common(request, ctx, "report"),
            "rep": rep,
            "markets": markets,
            "loading": bool(p and p.loading),
            "progress": p,
            "has_data": has_data,
            "dir_text": dir_text,
            "chart_symbols": [m["symbol"] for m in markets if m["pairs"]] or ["BTC-USD"],
            "start": rep["window_start_ms"],
            "end": rep["window_end_ms"],
            "LONG_STRIKE": report.LONG_STRIKE,
            "STRIKE": STRIKE,
        },
    )


def dir_text(direction: str, other: str) -> str:
    o = VENUE_NAMES.get(other, other)
    if direction == report.LONG_STRIKE:
        return f"Long Strike / short {o}"
    return f"Long {o} / short Strike"
