"""Shared runtime: build the app context and run the live poller and history backfill.

Used by the FastAPI app (app.main) and by the stdio MCP server (python -m app.mcp), so both
serve the same engine from the same kind of live state.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from app import api
from app.adapters.base import UpstreamClient
from app.adapters.registry import ADAPTERS
from app.backfill import Backfiller
from app.config import STRIKE, SYMBOL_MAP, Settings
from app.db import Store
from app.discovery import Discovery, discover
from app.engine import Engine
from app.middleware import SlidingWindowLimiter
from app.poller import Poller
from app.state import LiveState

log = logging.getLogger("strikeedge")


def build_context(
    settings: Settings | None = None,
    *,
    store: Store | None = None,
    state: LiveState | None = None,
    now_ms: Callable[[], int] | None = None,
    db_path: str = "strikeedge.db",
    limiter: SlidingWindowLimiter | None = None,
) -> api.Context:
    settings = settings or Settings.from_env()
    now = now_ms or (lambda: int(time.time() * 1000))
    store = store or Store(db_path)
    state = state or LiveState()
    engine = Engine(settings, state, store, now, dict(SYMBOL_MAP))  # replaced by discovery
    return api.Context(settings, state, store, engine, now, limiter=limiter)


async def backfill_loop(bf: Backfiller, every_seconds: float = 1800.0) -> None:
    """Initial history backfill, then a refresh every 30 minutes (incremental)."""
    while True:
        try:
            await bf.run()
        except Exception:
            log.exception("backfill pass failed")
        await asyncio.sleep(every_seconds)


async def _listing(adapter):
    try:
        return await adapter.list_markets()
    except Exception as exc:  # recorded per venue; never read as "not listed"
        return exc


async def refresh_markets(ctx: api.Context, adapters: dict) -> Discovery:
    """Run discovery against every venue's listing and switch the app to the result.

    The new map replaces the old one in a single assignment, so a request being served keeps a
    consistent map. Poller, backfill and adapters pick it up on their next pass.
    """
    others = {v: await _listing(a) for v, a in adapters.items() if v != STRIKE}
    d = discover(await _listing(adapters[STRIKE]), others, ctx.engine.markets, ctx.now_ms())
    for v, err in d.venue_errors.items():
        log.warning("market listing for %s failed: %s", v, err)
    apply_discovery(ctx, d, adapters)
    return d


def apply_discovery(ctx: api.Context, d: Discovery, adapters: dict | None = None) -> None:
    ctx.discovery = d
    ctx.engine.markets = dict(d.markets)
    markets = list(d.markets.values())
    for a in (adapters or {}).values():
        a.set_markets(markets)
    if ctx.poller is not None:
        ctx.poller.markets = markets
    if ctx.backfiller is not None:
        ctx.backfiller.markets = markets
    ctx._report_cache = None


async def discovery_loop(ctx: api.Context, adapters: dict, every_seconds: float = 3600.0) -> None:
    """Re-discover markets every hour, so new Strike listings appear without a deploy."""
    while True:
        await asyncio.sleep(every_seconds)
        try:
            await refresh_markets(ctx, adapters)
        except Exception:
            log.exception("market discovery failed")


@asynccontextmanager
async def background(ctx: api.Context) -> AsyncIterator[None]:
    """Run the 60 second poller and the history backfill until the context exits."""
    settings, state, store, now = ctx.settings, ctx.state, ctx.store, ctx.now_ms
    f = settings.budget_fraction
    adapters = {v: cls.create(list(ctx.engine.markets.values()), f) for v, cls in ADAPTERS.items()}
    clients: dict[str, UpstreamClient] = {v: a.client for v, a in adapters.items()}
    ctx.clients = clients
    enabled = {v: a for v, a in adapters.items() if v in settings.enabled_venues}
    tasks: list[asyncio.Task] = []

    async def start() -> None:
        for a in adapters.values():  # rate limits, contract sizes; failures are tolerated
            with contextlib.suppress(Exception):
                await a.start(f)
        try:  # before the first poll, so new Strike markets are polled from the start
            await refresh_markets(ctx, adapters)
        except Exception:
            log.exception("market discovery failed; using the last-known market map")
        current = list(ctx.engine.markets.values())
        ctx.poller = Poller(settings, state, store, enabled, current, now)
        ctx.backfiller = Backfiller(store, enabled, current, now_ms=now)
        tasks.append(asyncio.create_task(ctx.poller.run_forever(), name="poller"))
        tasks.append(asyncio.create_task(backfill_loop(ctx.backfiller), name="backfill"))
        tasks.append(asyncio.create_task(discovery_loop(ctx, adapters), name="discovery"))

    tasks.append(asyncio.create_task(start(), name="startup"))
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        for c in clients.values():
            await c.aclose()
