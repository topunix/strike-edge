"""Configuration: venues, fees, funding conventions and the symbol map.

Funding conventions (all verified against live responses, see tests/fixtures):

Strike    premiumIndex.fundingRate is the HOURLY rate (interval 1h). Positive rate
          means longs pay shorts. Paid hourly. Fees: taker 0.050%, maker -0.005%
          (rebate), base tier (Tier 0) per https://docs.strikefinance.org/perpetuals/trading-fees.md
Hyperliquid  metaAndAssetCtxs.funding is the HOURLY rate. Positive means longs pay
          shorts. Fees (docs, base tier): taker 0.045%, maker 0.015%. Markets on
          HIP-3 builder dexes (xyz:*) carry an extra deployer fee share that is
          not exposed by the public API; HL_HIP3_FEE_MULTIPLIER scales the base
          fees for those markets (default 1.0, unverified, see README).
OKX       funding-rate.fundingRate is the rate for ONE interval. The interval is
          derived per instrument from nextFundingTime - fundingTime (usually 8h,
          4h or 1h). Positive means longs pay shorts. Fees (docs, regular user
          tier 1): taker 0.050%, maker 0.020%. Order book sizes are in contracts;
          base units = contracts * ctVal * ctMult from /public/instruments.
Binance is intentionally not supported: it geo-blocks US servers (HTTP 451).

Strike sends no used-weight or rate-limit headers (checked 2026-10-21), so per-endpoint
weights are assumed: premiumIndex 10, ticker/24hr 40, exchangeInfo 10, depth(50) 5,
funding history 10. Any such header seen later is recorded in /healthz.

Rate limit budgets are 50% of the published limits (Hyperliquid 1200 weight/min per
IP; OKX 10 to 40 requests per 2s depending on endpoint; Strike rateLimits from
/v2/exchangeInfo, read at startup, 2400 weight/min when last checked).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import quote

STRIKE = "strike"
HYPERLIQUID = "hyperliquid"
OKX = "okx"
ALL_VENUES = (STRIKE, HYPERLIQUID, OKX)

# Product tagline. Its closing phrase is allowed only inside this exact string; the rename
# guard in tests/test_rename.py enforces that.
TAGLINE = "Find the better trade. Strike fast."

STRIKE_BASE = "https://api.strikefinance.org"
HL_BASE = "https://api.hyperliquid.xyz"
OKX_BASE = "https://www.okx.com"

# Fee rates are fractions of notional. Negative means rebate.
FEES: dict[str, dict[str, float]] = {
    STRIKE: {"taker": 0.00050, "maker": -0.00005},
    HYPERLIQUID: {"taker": 0.00045, "maker": 0.00015},
    OKX: {"taker": 0.00050, "maker": 0.00020},
}

# A venue's data older than this is stale: greyed out and excluded from rankings.
STALE_AFTER_MS = 5 * 60 * 1000
# Confidence "fresh" threshold: all legs younger than this.
FRESH_MS = 2 * 60 * 1000

PRESETS_HOURS = {"1d": 24, "1w": 168, "1m": 720}


@dataclass(frozen=True)
class MarketMap:
    """One Strike market and its exact-underlying counterparts on other venues."""

    strike: str  # e.g. "BTC-USD"
    hl_coin: str | None = None  # "BTC" or "xyz:TSLA" (HIP-3 dex prefix)
    okx_inst: str | None = None  # "BTC-USDT-SWAP"
    note: str = ""  # contract differences shown in the UI and README
    asset_class_hint: str | None = None  # from venue categories, for unreviewed markets only
    unreviewed: bool = False  # base not in the reviewed table (ASSET_CLASS)
    # Venues where the match is unknown: (venue, "ambiguous" or "listing_failed"). Never "not
    # listed": a venue in this list may well list the market.
    unresolved: tuple[tuple[str, str], ...] = ()

    @property
    def base(self) -> str:
        return self.strike.removesuffix("-USD")

    @property
    def ticker_only(self) -> bool:
        """True when the match is by ticker only (contract equivalence unverified)."""
        if self.base in _PRIVATE_NAMES:
            return True
        return self.unreviewed and bool(self.hl_coin or self.okx_inst)

    @property
    def asset_class(self) -> str:
        return ASSET_CLASS.get(self.base) or self.asset_class_hint or "unknown"

    def fee_unverified(self, venue: str) -> bool:
        """HIP-3 deployer fee is not exposed by the Hyperliquid API."""
        return venue == HYPERLIQUID and self.hl_dex is not None

    @property
    def hl_dex(self) -> str | None:
        if self.hl_coin and ":" in self.hl_coin:
            return self.hl_coin.split(":", 1)[0]
        return None


# --- Matching rules for market discovery (app/discovery.py) --------------------------------
# Markets are discovered from Strike's own listing and matched against each venue's listing.
# These tables hold what discovery cannot read from the APIs: venue-specific names for the same
# underlying, reviewed non-matches and reviewed ambiguities. Only exact underlying matches count.
# Contract differences: Hyperliquid collateral is USDC, OKX swaps are USDT-margined; TradFi
# markets follow underlying market hours, and reference-price methodology differs per venue.
VENUE_ALIASES: dict[str, dict[str, str]] = {  # Strike base -> the venue's base for it
    HYPERLIQUID: {"XAU": "GOLD", "XAG": "SILVER", "WTI": "CL"},
    OKX: {"WTI": "CL", "SP500": "US500", "NAS100": "US100"},
}
NO_MATCH: dict[tuple[str, str], str] = {  # reviewed: a similar listing is not the same underlying
    (HYPERLIQUID, "NAS100"): "Hyperliquid xyz:XYZ100 is its own index, not the Nasdaq-100.",
}
REVIEWED_AMBIGUOUS: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {
    (HYPERLIQUID, "SKHYNIX"): (
        ("SKHX", "SKHY"),
        "Hyperliquid xyz lists SKHX and SKHY; which one tracks the same listing is not verified.",
    ),
}

_NOTES = {
    "WTI": "WTI crude futures reference. xyz:CL and OKX CL track front-month futures; roll "
    "timing and trading hours differ.",
    "SP500": "S&P 500 index reference: Hyperliquid xyz:SP500, OKX US500.",
    "NAS100": "Nasdaq-100 index: OKX US100 only. Hyperliquid xyz:XYZ100 is not mapped "
    "(own index, not an exact match).",
    "SKHYNIX": "OKX SKHYNIX only. Hyperliquid xyz lists SKHX and SKHY, not mapped "
    "(underlying listing ambiguous).",
    "NIGHT": "OKX only. Not listed on Hyperliquid.",
}
_PRIVATE_NAMES = ("CXMT", "DRAM", "MINIMAX", "SPCX", "UNITREE", "ZHIPU")
_PRIVATE_NOTE = (
    "Ticker match across venues; reference-price methodology is not verified and may differ."
)
_UNREVIEWED_NOTE = (
    "Newly listed market, matched by venue listings only. The underlying has not been reviewed "
    "yet, so this is a ticker match until it is."
)


def market_note(base: str) -> str:
    if base in _PRIVATE_NAMES:
        return _PRIVATE_NOTE
    if base not in ASSET_CLASS:
        return _UNREVIEWED_NOTE
    return _NOTES.get(base, "")


# --- Trading hours (simple, no external calendar) --------------------------
# Asset classes: crypto (24/7), us_equity (NYSE regular hours Mon-Fri 09:30-16:00
# America/New_York, closed on the holidays below), kr_equity (KRX 09:00-15:30
# Asia/Seoul, weekends only, Korean holidays not modelled), futures_24x5 (index and
# metals/energy: Sunday 18:00 ET to Friday 17:00 ET with a daily 17:00-18:00 ET
# break), private (pre-IPO names, hours unknown).
# Perps on every venue trade 24/7, but while the underlying market is closed the
# reference price is stale or gapped, so confidence is set to Low for those rows.
# This table is also the list of reviewed markets: a discovered market whose base is not here is
# flagged unreviewed (a ticker-only match). AAVE, AMD, DOGE, ENA, INTC, LIT, MSTR, SUI and UNI
# were reviewed on 2026-12-10: same-name listings on Hyperliquid and OKX, mark prices within 1% of
# Strike's.
ASSET_CLASS: dict[str, str] = {
    **dict.fromkeys(
        ("ADA", "BNB", "BTC", "ETH", "HYPE", "NEAR", "NIGHT", "PUMP", "SOL", "XRP", "ZEC"),
        "crypto",
    ),
    **dict.fromkeys(("AAVE", "DOGE", "ENA", "LIT", "SUI", "UNI"), "crypto"),
    **dict.fromkeys(("AAOI", "COIN", "CRCL", "GOOGL", "MU", "NVDA", "SNDK", "TSLA"), "us_equity"),
    **dict.fromkeys(("AMD", "INTC", "MSTR"), "us_equity"),
    "SKHYNIX": "kr_equity",
    **dict.fromkeys(("SP500", "NAS100", "XAU", "XAG", "WTI"), "futures_24x5"),
    **dict.fromkeys(("CXMT", "DRAM", "MINIMAX", "SPCX", "UNITREE", "ZHIPU"), "private"),
}
# NYSE full-day closures as known when written; update yearly. ISO dates.
US_EQUITY_HOLIDAYS = frozenset(
    {
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    }
)  # fmt: skip
FUTURES_HOLIDAYS = frozenset({"2026-12-25", "2027-01-01", "2027-12-24"})

# --- Last-known market map --------------------------------------------------------------
# The live market list comes from discovery (app/discovery.py) at startup and every hour. This
# map is only the fallback used until the first discovery succeeds, or while Strike's own listing
# cannot be fetched. It is the result of discovery on the listings saved in tests/fixtures
# (2026-10-21); tests/test_discovery.py checks that the two agree.
# (Strike market, Hyperliquid coin, OKX instrument). None: not listed.
_LAST_KNOWN: tuple[tuple[str, str | None, str | None], ...] = (
    ("AAOI-USD", "xyz:AAOI", "AAOI-USDT-SWAP"), ("ADA-USD", "ADA", "ADA-USDT-SWAP"),
    ("BNB-USD", "BNB", "BNB-USDT-SWAP"), ("BTC-USD", "BTC", "BTC-USDT-SWAP"),
    ("COIN-USD", "xyz:COIN", "COIN-USDT-SWAP"), ("CRCL-USD", "xyz:CRCL", "CRCL-USDT-SWAP"),
    ("CXMT-USD", "xyz:CXMT", "CXMT-USDT-SWAP"), ("DRAM-USD", "xyz:DRAM", "DRAM-USDT-SWAP"),
    ("ETH-USD", "ETH", "ETH-USDT-SWAP"), ("GOOGL-USD", "xyz:GOOGL", "GOOGL-USDT-SWAP"),
    ("HYPE-USD", "HYPE", "HYPE-USDT-SWAP"), ("MINIMAX-USD", "xyz:MINIMAX", "MINIMAX-USDT-SWAP"),
    ("MU-USD", "xyz:MU", "MU-USDT-SWAP"), ("NAS100-USD", None, "US100-USDT-SWAP"),
    ("NEAR-USD", "NEAR", "NEAR-USDT-SWAP"), ("NIGHT-USD", None, "NIGHT-USDT-SWAP"),
    ("NVDA-USD", "xyz:NVDA", "NVDA-USDT-SWAP"), ("PUMP-USD", "PUMP", "PUMP-USDT-SWAP"),
    ("SKHYNIX-USD", None, "SKHYNIX-USDT-SWAP"), ("SNDK-USD", "xyz:SNDK", "SNDK-USDT-SWAP"),
    ("SOL-USD", "SOL", "SOL-USDT-SWAP"), ("SP500-USD", "xyz:SP500", "US500-USDT-SWAP"),
    ("SPCX-USD", "xyz:SPCX", "SPCX-USDT-SWAP"), ("TSLA-USD", "xyz:TSLA", "TSLA-USDT-SWAP"),
    ("UNITREE-USD", "xyz:UNITREE", "UNITREE-USDT-SWAP"), ("WTI-USD", "xyz:CL", "CL-USDT-SWAP"),
    ("XAG-USD", "xyz:SILVER", "XAG-USDT-SWAP"), ("XAU-USD", "xyz:GOLD", "XAU-USDT-SWAP"),
    ("XRP-USD", "XRP", "XRP-USDT-SWAP"), ("ZEC-USD", "ZEC", "ZEC-USDT-SWAP"),
    ("ZHIPU-USD", "xyz:ZHIPU", "ZHIPU-USDT-SWAP"),
)  # fmt: skip
_LAST_KNOWN_UNRESOLVED = {"SKHYNIX-USD": ((HYPERLIQUID, "ambiguous"),)}

SYMBOL_MAP: dict[str, MarketMap] = {
    s: MarketMap(
        s, hl, okx, market_note(s.removesuffix("-USD")),
        unresolved=_LAST_KNOWN_UNRESOLVED.get(s, ()),
    )
    for s, hl, okx in _LAST_KNOWN
}  # fmt: skip

# --- TradFi / RWA classification ------------------------------------------
# Default rule (Strike funding docs): interestRate == 0 and interestRateDampener > 0
# on premiumIndex means a TradFi/RWA market. Overrides below always win.
FORCE_TRADFI: set[str] = set()
FORCE_CRYPTO: set[str] = set()


def is_tradfi(
    symbol: str,
    interest_rate: float | None,
    dampener: float | None,
    force_tradfi: set[str] | None = None,
    force_crypto: set[str] | None = None,
) -> bool:
    """Classify a Strike market as TradFi/RWA (stocks, indices, commodities)."""
    ft = FORCE_TRADFI if force_tradfi is None else force_tradfi
    fc = FORCE_CRYPTO if force_crypto is None else force_crypto
    if symbol in ft:
        return True
    if symbol in fc:
        return False
    if interest_rate is None or dampener is None:
        return False
    return interest_rate == 0 and dampener > 0


STRIKE_MARKET_URL = "https://v2.strikefinance.org/trade/{base}"


@dataclass(frozen=True)
class Settings:
    strike_referral_code: str | None = None
    enabled_venues: tuple[str, ...] = (STRIKE, HYPERLIQUID, OKX)
    default_notional: float = 10_000.0
    default_hours: float = 24.0  # API default holding period
    home_hours: float = 168.0  # dashboard default (1 week)
    hl_hip3_fee_multiplier: float = 1.0
    report_slippage_bps_per_fill: float = 2.0
    budget_fraction: float = 0.5
    fees: dict[str, dict[str, float]] = field(
        default_factory=lambda: {k: dict(v) for k, v in FEES.items()}
    )

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env
        venues = tuple(
            v.strip().lower()
            for v in e.get("ENABLED_VENUES", ",".join((STRIKE, HYPERLIQUID, OKX))).split(",")
            if v.strip().lower() in ALL_VENUES
        )
        return cls(
            strike_referral_code=e.get("STRIKE_REFERRAL_CODE") or None,
            enabled_venues=venues or (STRIKE,),
            default_notional=float(e.get("DEFAULT_NOTIONAL", "10000")),
            default_hours=float(e.get("DEFAULT_HOURS", "24")),
            home_hours=float(e.get("HOME_DEFAULT_HOURS", "168")),
            hl_hip3_fee_multiplier=float(e.get("HL_HIP3_FEE_MULTIPLIER", "1.0")),
            report_slippage_bps_per_fill=float(e.get("REPORT_SLIPPAGE_BPS_PER_FILL", "2.0")),
        )

    def fee_rate(self, venue: str, mode: str, market: MarketMap | None = None) -> float:
        rate = self.fees[venue][mode]
        if venue == HYPERLIQUID and market is not None and market.hl_dex:
            rate *= self.hl_hip3_fee_multiplier
        return rate

    def market_url(self, base: str) -> str:
        """Plain link to one market on Strike's web app (no referral, no builder code).

        Strike does not document market URLs. Its own navigation links /trade/btc, and the
        /trade/[token] route was checked on 2026-12-10 to open the right market for every live
        Strike market from the lower-case base. Fixed host; the base is URL-quoted.
        """
        return STRIKE_MARKET_URL.format(base=quote(base.lower(), safe=""))

    def trade_url(self) -> str:
        if self.strike_referral_code:
            return f"https://v2.strikefinance.org/referral/accept?code={self.strike_referral_code}"
        return "https://v2.strikefinance.org"
