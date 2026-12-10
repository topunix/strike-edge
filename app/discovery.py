"""Automatic market discovery: Strike's market list, matched against every other venue.

Steps:
1. Strike's own listing (`list_markets`) gives the markets to compare. Only active perpetuals
   quoted in a USD-pegged currency are used; anything else is reported in `skipped`.
2. Each Strike market is normalized to `<BASE>-USD` and its base is translated to each venue's
   naming with the reviewed alias table in app/config.py (for example XAU is GOLD on Hyperliquid's
   xyz dex and CL is WTI on OKX). There is no suffix stripping.
3. Candidates on the other venue must be: perpetual, active, linear (not inverse), quoted in a
   USD-pegged currency, settled in a USD-pegged stablecoin, and on the expected Hyperliquid dex.
4. Exactly one candidate: matched. None: not listed. More than one that a documented rule cannot
   separate (or a reviewed "ambiguous" entry, or a contract-size variant such as kPEPE): reported
   as ambiguous with its candidates, never guessed.
5. A venue whose listing failed is never reported as "not listed". Markets keep the native id
   from the last successful listing; markets without one are `listing_failed`.

Matches whose base is not in the reviewed table are kept but flagged `unreviewed`, which the
app treats as a ticker-only match (Low confidence, left out of default rankings) until a human
checks the underlying and adds it to the table.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.adapters.contract import PERPETUAL, ListedMarket
from app.config import (
    ALL_VENUES,
    ASSET_CLASS,
    HYPERLIQUID,
    NO_MATCH,
    OKX,
    REVIEWED_AMBIGUOUS,
    STRIKE,
    VENUE_ALIASES,
    MarketMap,
    market_note,
)

USD_PEGGED = ("USD", "USDT", "USDC")
# When one venue lists the same underlying in several stablecoins, prefer this order. OKX's
# USDT-margined swaps are its main books; this is a rule, applied only between candidates that
# differ in nothing but the settlement currency.
SETTLE_PREFERENCE = ("USDT", "USDC", "USD")
HL_CRYPTO_DEX: str | None = None  # crypto on the main dex
HL_TRADFI_DEX = "xyz"  # stocks, indices and commodities on the xyz HIP-3 dex

MATCHED = "matched"
NOT_LISTED = "not_listed"
AMBIGUOUS = "ambiguous"
LISTING_FAILED = "listing_failed"

# How each match status maps onto the three data states (Phase 2 contract).
DATA_STATE = {
    MATCHED: "available",  # or "unavailable" when its live data is missing or stale
    NOT_LISTED: "not_listed",
    AMBIGUOUS: "unavailable",
    LISTING_FAILED: "unavailable",
}


@dataclass(frozen=True)
class VenueMatch:
    venue: str
    status: str  # MATCHED, NOT_LISTED, AMBIGUOUS or LISTING_FAILED
    native_symbol: str | None = None
    candidates: tuple[str, ...] = ()
    reason: str | None = None


@dataclass
class Discovery:
    source: str  # "discovered" (from live listings) or "last_known" (fallback map)
    ts_ms: int | None
    markets: dict[str, MarketMap]
    matches: dict[str, dict[str, VenueMatch]]
    venue_errors: dict[str, str] = field(default_factory=dict)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (strike native, reason)

    def ambiguous(self) -> list[tuple[str, VenueMatch]]:
        return [
            (sym, vm)
            for sym, by_v in self.matches.items()
            for vm in by_v.values()
            if vm.status == AMBIGUOUS
        ]


def normalize(strike_market: ListedMarket) -> str:
    return f"{strike_market.base}-USD"


def _usable_strike(m: ListedMarket) -> str | None:
    """Why a Strike listing is skipped, or None when it is compared."""
    if m.contract_type != PERPETUAL:
        return f"contract type {m.contract_type}"
    if not m.active:
        return "not trading"
    if m.quote not in USD_PEGGED:
        return f"quote currency {m.quote}"
    return None


def _usable_other(m: ListedMarket) -> bool:
    return (
        m.contract_type == PERPETUAL
        and m.active
        and m.linear
        and m.quote in USD_PEGGED
        and m.settle in USD_PEGGED
    )


def _expected_hl_dex(base: str) -> tuple[str | None, ...]:
    cls = ASSET_CLASS.get(base)
    if cls is None:
        return (HL_CRYPTO_DEX, HL_TRADFI_DEX)  # unreviewed: either, ambiguity reported
    return (HL_CRYPTO_DEX,) if cls == "crypto" else (HL_TRADFI_DEX,)


def match_venue(base: str, venue: str, listing: list[ListedMarket]) -> VenueMatch:
    """Match one Strike base asset against one venue's listing."""
    if (venue, base) in NO_MATCH:
        return VenueMatch(venue, NOT_LISTED, reason=NO_MATCH[(venue, base)])
    want = VENUE_ALIASES.get(venue, {}).get(base, base)
    usable = [m for m in listing if _usable_other(m)]
    if (venue, base) in REVIEWED_AMBIGUOUS:
        names, why = REVIEWED_AMBIGUOUS[(venue, base)]
        listed = tuple(sorted(m.native_symbol for m in usable if m.base in names))
        if listed:
            return VenueMatch(venue, AMBIGUOUS, candidates=listed, reason=why)
    cands = [m for m in usable if m.base == want]
    if venue == HYPERLIQUID:
        cands = [m for m in cands if m.group in _expected_hl_dex(base)]
        scaled = [m for m in usable if m.base == f"k{want}" and m.group == HL_CRYPTO_DEX]
        if scaled and not cands:
            return VenueMatch(
                venue, AMBIGUOUS, candidates=tuple(m.native_symbol for m in scaled),
                reason="listed only as a 1000x contract-size variant",
            )  # fmt: skip
    if len(cands) > 1:
        ranked = sorted(
            cands,
            key=lambda m: (
                SETTLE_PREFERENCE.index(m.settle) if m.settle in SETTLE_PREFERENCE else 99
            ),
        )
        same_but_settle = len({(m.base, m.group) for m in cands}) == 1  # stablecoins differ only
        if same_but_settle and ranked[0].settle != ranked[1].settle:
            cands = ranked[:1]
    if not cands:
        return VenueMatch(venue, NOT_LISTED)
    if len(cands) > 1:
        return VenueMatch(
            venue, AMBIGUOUS, candidates=tuple(sorted(m.native_symbol for m in cands)),
            reason="more than one listing fits the same underlying",
        )  # fmt: skip
    return VenueMatch(venue, MATCHED, native_symbol=cands[0].native_symbol)


def _hint(by_v: Mapping[str, VenueMatch], listings) -> str | None:
    """Asset class for an unreviewed market from the venues' own categories."""
    okx = by_v.get(OKX)
    if okx and okx.status == MATCHED and isinstance(listings.get(OKX), list):
        cat = next((m.group for m in listings[OKX] if m.native_symbol == okx.native_symbol), None)
        return {"1": "crypto", "3": "us_equity", "4": "futures_24x5"}.get(cat or "")
    hl = by_v.get(HYPERLIQUID)
    if hl and hl.status == MATCHED and hl.native_symbol and ":" not in hl.native_symbol:
        return "crypto"
    return None


def build_market(sym: str, base: str, by_v: Mapping[str, VenueMatch], hint: str | None):
    def native(v: str) -> str | None:
        vm = by_v.get(v)
        return vm.native_symbol if vm and vm.status == MATCHED else None

    unresolved = tuple(
        (v, vm.status) for v, vm in by_v.items() if vm.status in (AMBIGUOUS, LISTING_FAILED)
    )
    return MarketMap(
        sym,
        native(HYPERLIQUID),
        native(OKX),
        market_note(base),
        asset_class_hint=hint,
        unreviewed=base not in ASSET_CLASS,
        unresolved=unresolved,
    )


def discover(
    strike_listing: list[ListedMarket] | BaseException,
    listings: Mapping[str, list[ListedMarket] | BaseException],
    previous: Mapping[str, MarketMap],
    now_ms: int,
) -> Discovery:
    """Build the market map. `listings` holds each other venue's listing or the error it raised.

    `previous` is the map in use (the last discovery, or the last-known fallback). It is returned
    unchanged when Strike's own listing failed, and supplies native ids for venues whose listing
    failed this time.
    """
    errors = {v: _err(x) for v, x in listings.items() if isinstance(x, BaseException)}
    if isinstance(strike_listing, BaseException):
        errors[STRIKE] = _err(strike_listing)
        prev = from_map(previous)
        prev.venue_errors = errors
        prev.ts_ms = now_ms
        return prev
    markets: dict[str, MarketMap] = {}
    matches: dict[str, dict[str, VenueMatch]] = {}
    skipped: list[tuple[str, str]] = []
    for sm in strike_listing:
        why = _usable_strike(sm)
        if why:
            skipped.append((sm.native_symbol, why))
            continue
        sym = normalize(sm)
        if sym in markets:
            skipped.append((sm.native_symbol, f"duplicate of {sym}"))
            continue
        by_v: dict[str, VenueMatch] = {STRIKE: VenueMatch(STRIKE, MATCHED, sm.native_symbol)}
        for venue in (v for v in ALL_VENUES if v != STRIKE):
            listing = listings.get(venue)
            if isinstance(listing, BaseException) or listing is None:
                old = previous.get(sym)
                kept = _previous_native(venue, old)
                by_v[venue] = (
                    VenueMatch(venue, MATCHED, kept, reason="kept from the last successful listing")
                    if kept
                    else VenueMatch(venue, LISTING_FAILED, reason=errors.get(venue, "not fetched"))
                )
            else:
                by_v[venue] = match_venue(sm.base, venue, listing)
        markets[sym] = build_market(sym, sm.base, by_v, _hint(by_v, listings))
        matches[sym] = by_v
    order = sorted(markets)  # stable, alphabetical, whatever order the venue lists them in
    return Discovery(
        "discovered",
        now_ms,
        {k: markets[k] for k in order},
        {k: matches[k] for k in order},
        errors,
        skipped,
    )


def _previous_native(venue: str, m: MarketMap | None) -> str | None:
    if m is None:
        return None
    from app.adapters import registry

    return registry.native_symbol(venue, m)


def _err(x: BaseException) -> str:
    return f"{type(x).__name__}: {x}"[:300]


def from_map(markets: Mapping[str, MarketMap]) -> Discovery:
    """Describe an existing map (the last-known fallback) in discovery terms."""
    from app.adapters import registry

    matches: dict[str, dict[str, VenueMatch]] = {}
    for sym, m in markets.items():
        unresolved = dict(m.unresolved)
        by_v = {}
        for v in ALL_VENUES:
            native = registry.native_symbol(v, m)
            if native:
                by_v[v] = VenueMatch(v, MATCHED, native)
            elif v in unresolved:
                # No listing here, so no native candidates: the reviewed reason only.
                why = REVIEWED_AMBIGUOUS.get((v, m.base), ((), None))[1]
                by_v[v] = VenueMatch(v, unresolved[v], reason=why)
            else:
                by_v[v] = VenueMatch(v, NOT_LISTED, reason=NO_MATCH.get((v, m.base)))
        matches[sym] = by_v
    return Discovery("last_known", None, dict(markets), matches)
