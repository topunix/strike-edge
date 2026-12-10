# Handoff: upgrades run

Working notes for the unattended run of Phases 0 to 5. Each phase adds a section. Phases 6 and 7
are out of scope for this run and were not started.

## Phase 0: Orient

### Starting point

- Working tree was clean at the start.
- Starting commit: `5e6d0e22fd3e060fdf03a2d3ad6c4fb5f3a54cfc` ("Fix Octav Perps link in README"). `main`,
  `origin/main` and the session branch all pointed at this commit.
- Work branch: a local branch named in the task prompt, created from that commit. `main` is untouched.
  Nothing is pushed.
- Branch note: the session environment also named a branch (`claude/strike-edge-business-upgrades-bpx1qp`).
  The task prompt names a different local branch explicitly, so the work is on that branch,
  local only. Because nothing is pushed, the commits exist only in this container until someone pushes
  them.

### Toolchain

- Python: the container has 3.13.18. The project declares `requires-python = ">=3.12"` and Render pins
  `PYTHON_VERSION=3.12.7`.
- Dependency manager: plain pip with `requirements.txt` (runtime) and `requirements-dev.txt` (dev). Both
  use lower bounds only, nothing is pinned or locked. `pyproject.toml` holds tool config only (ruff,
  pytest), not dependencies.
- The container had no project dependencies installed. A virtualenv was created at `.venv` (already in
  `.gitignore`) with `pip install -r requirements.txt -r requirements-dev.txt`. No dependency file was
  changed. Resolved versions: fastapi 0.166.0, httpx 0.29.0, Jinja2 3.1.6, mcp 2.3.0, pydantic 2.14.4,
  uvicorn 0.56.0, pytest 9.2.0, pytest-asyncio 1.5.0, ruff 0.17.6, playwright 1.65.3.
- Playwright: `scripts/check_layout.py` falls back to `/opt/pw-browsers/chromium` when the bundled
  browser is missing, so the browser test runs here.

### Code map

- `app/config.py`: venues, fee table, funding conventions, the hand-written Strike market list
  (`STRIKE_SYMBOLS`, 31 markets) and the symbol map (`SYMBOL_MAP`, built from per-venue tuples such as
  `_HL_MAIN`, `_OKX_CRYPTO`, `_HL_XYZ_SAME`, renames and notes), asset classes, `Settings.from_env`,
  and `trade_url()` (applies `STRIKE_REFERRAL_CODE` when set).
- `app/adapters/`: `base.py` (token bucket, retrying `UpstreamClient`), `strike.py`, `hyperliquid.py`,
  `okx.py`. Each adapter has `fetch_quotes`, `fetch_book`, `fetch_funding_history` plus pure `parse_*`
  functions. There is no shared interface class; the poller and backfill use duck typing.
- `app/models.py`: `Funding`, `Book`, `Quote`, `FundingPoint` dataclasses.
- `app/state.py`: in-memory `LiveState` written by the poller.
- `app/poller.py`: 60 second cycle, per-venue isolation, staggered book fetches. Book targets are chosen
  with venue-specific `if` branches over `MarketMap` fields.
- `app/backfill.py`: 30 day funding history backfill into SQLite.
- `app/engine.py`: the comparison engine (holding cost, switch, two-leg opportunities, Strike-only rows).
  Shared by API, web and MCP.
- `app/calc.py`: pure cost math. `app/report.py`: 30 day report math. `app/hours.py`: market hours.
- `app/api.py`: `/api/v1/*`, `/healthz`, `/llms.txt`. `app/schemas.py`: response models.
- `app/web.py` and `app/templates/`: dashboard (`/`, tabs opps, all, unranked, hold, only, switch) and
  `/report`. `base.html` holds the per-venue freshness pills in the header.
- `app/mcp/`: MCP server with tools `get_opportunities`, `get_holding_cost`, `get_report`,
  `get_switch_estimate`, mounted at `/mcp` and runnable over stdio.
- `app/middleware.py`: inbound sliding-window rate limit and a 30 second response cache.
- `render.yaml`: one free web service, deploys `main` on every commit, no disk.
- There is no separate roadmap file. The roadmap is the README section "What's next".

### How tests reach venue data

- No test hits a live endpoint by default.
- Saved real API responses in `tests/fixtures/*.json` are fed to the adapters' pure `parse_*` functions
  (`tests/test_adapters.py`) and assembled into a full `LiveState` by `tests/helpers.py::build_state`.
- Transport-level tests use `httpx.MockTransport` (`test_ratelimit.py`, `test_history.py`,
  `test_report_guards.py`). Poller and backfill tests use fake adapters (`FakeAdapter`, `FakeSource`).
- One live smoke test (`tests/test_live_smoke.py`) is marked `live` and skipped unless `--live` or
  `RUN_LIVE=1`. It asserts exactly 31 Strike markets, which is no longer true live (see below), so it
  would fail if run today. It was not run.
- The browser test (`tests/test_browser.py`) runs the app on fixture data with Playwright.

### Baseline test run

`.venv/bin/python -m pytest -q`: **283 passed, 1 skipped** (the live smoke test). No pre-existing
failures. `ruff check .` passes. `ruff format --check .` reports one pre-existing difference, in a code
block inside `README.md`; it is not a Python file and was left alone.

### Persistence

- SQLite file at `DB_PATH` (default `strikeedge.db`): funding history, 7 days of live snapshots, backfill
  state.
- In memory only: live quotes and books (`LiveState`), the inbound rate limiter, the response cache and
  the report cache.
- Render: the blueprint is the free plan with no persistent disk. The disk resets on restart and on every
  deploy, so nothing survives a restart; history re-backfills in about 3 minutes. Anything that must
  persist (for example API keys in Phase 7) cannot live on this disk.

### Live check (read only, 2026-12-10)

- Strike `exchangeInfo` and `premiumIndex` list **41** markets, not 31 (code) and not 34 (prompt). New
  since the code was written: AAVE, AMD, ANT, DOGE, ENA, INTC, LIT, MSTR, SUI, UNI. All have
  `contractType: PERPETUAL`, `quoteAsset: USD`, `marginAsset: USD`, `status: trading`.
- `app/config.py` comments say Strike's margin asset is USDT; the live `exchangeInfo` says `USD`. This
  matters for Phase 3 settlement-currency matching and is recorded rather than resolved.
- Hyperliquid `metaAndAssetCtxs` (235 main-dex assets) and OKX `public/instruments?instType=SWAP`
  (560 instruments, linear and inverse) were reachable.

### Dependencies between phases

- Phase 3 (discovery) builds on the Phase 2 adapter method that lists markets.
- Phase 4 (action-first homepage) uses the existing engine plus Phase 3's discovered markets; its
  per-market "Open on Strike" link needs a Strike market URL format (checked in Phase 4).
- Phase 5 (htmx) reworks `index.html` and `web.py`, so it is done after Phase 4 and must carry Phase 4's
  new section into the swapped region.
- Phase 6 (new venues) depends on the Phase 2 contract tests and Phase 3 discovery.
- Phase 7 referral plumbing touches the same outbound links as Phase 4.

### Conflicts and flags between the prompt and the code

1. **Market count.** The prompt says 34 Strike markets; the live API has 41. Phase 3 computes counts, so
   no number is typed anywhere after it.
2. **Phase 2 is a refactor of an existing layer.** Adapters already exist but with no common interface
   and no market-listing method, and the market map is shaped around Strike (`hl_coin`, `okx_inst`
   fields). Phase 2 adds the interface around them rather than starting over.
3. **"Not listed" today is expressed by absence.** In `/api/v1/snapshot` and `holding-cost`, a venue that
   does not list a market is simply missing from the venue list; a venue that lists it but failed to
   return data is present with `null` values and `stale: true`. The three states are distinct, but only
   implicitly. Phase 2 must not change outputs, so an explicit field can only be added (additively) in a
   later phase.
4. **Referral links already exist.** `STRIKE_REFERRAL_CODE`, when set, is applied to every "Trade on
   Strike" link with no geo filter and no "affiliate link" label. Whether it is set on Render is unknown
   from the repo. Phase 7 is meant to address this; until then, if it is set in production, the live site
   carries unlabeled referral links. Not changed in this run (Phase 7 is out of scope). **Review this.**
5. **Phase 5 and external services.** The reverted htmx commit loaded htmx from the unpkg CDN at runtime.
   The rule "no new external services" argues for vendoring the file instead (decided in Phase 5).
6. **Phase 7(b) and persistence.** Render's free plan has no persistent disk. Durable API key storage
   needs either a paid Render disk or an external database, and both conflict with "no new external
   services or paid accounts". Phase 7 will need a decision from you.
7. **Guard tests limit wording.** `tests/test_rename.py` scans every text file for the old product name,
   the tagline's closing phrase outside the tagline, and some phrasings in marketing copy. New documents
   must respect those guards.
8. **Builder codes.** The README "What's next" already links Strike's builder code docs and describes
   builder codes as wallet-signed order flow. Phase 4 checks whether a code can be attached to a plain
   link.

### Pre-existing observations (not changed)

- `tests/test_live_smoke.py` hard-codes 31 Strike markets (would fail live today).
- `docs/TODO-rate-limit-client-key.md`: the inbound limiter keys on the first `X-Forwarded-For` entry,
  which a client controls. Known and accepted by the owner.

## Phase 1

The Phase 1 deliverable is kept outside the repository at the owner's request. No
application code changed in this phase.

### Tests

- 283 passed, 1 skipped (same as baseline).

## Phase 2: Venue adapter refactor

### What changed

- `app/adapters/contract.py` (new): `VenueAdapter` abstract base class, `ListedMarket` (one market
  as a venue lists it: native id, base, quote, settle currency, contract type, linear or inverse,
  group such as a Hyperliquid dex, active flag), `MarketData` (the per-market, per-venue contract:
  normalized and native id, funding per native interval, interval, per-hour rate, maker and taker
  fee, bid and ask depth in USD, source and retrieval timestamps, staleness, `status`), and the
  three status constants `available`, `not_listed`, `unavailable`.
- Interface methods: `create(markets, budget_fraction)`, optional `start(budget_fraction)`,
  `native_symbol(market)` (static), `list_markets()`, `fetch_quotes()`, `fetch_book(native)`,
  `fetch_funding_history(market, start, end)`, and a concrete `market_data(...)`.
- Strike, Hyperliquid and OKX adapters subclass it. New pure parsers `parse_markets` per venue
  (Strike `exchangeInfo`, Hyperliquid `meta` per dex, OKX `public/instruments?instType=SWAP`).
- `app/adapters/registry.py` (new): venue name to adapter class, plus `native_symbol(venue, m)`
  and `lists(venue, m)`. The venue-name branches in `engine.py` (`competitors`, `native`),
  `poller.py` (`_book_targets`), `backfill.py` (`has_market`), `report.py` (three loops) and
  `runtime.py` (client and adapter construction, startup hooks) now go through the registry.
- `tests/test_adapter_contract.py` (new, 32 tests): every adapter, against a MockTransport serving
  the saved fixtures, must list typed perpetual markets, include every mapped market in its
  listing, raise (never return empty) when the venue fails, return quotes keyed by normalized
  market with matching native ids and consistent per-hour funding, return a sorted uncrossed
  book, return sorted in-window history, and build `MarketData` correctly in all three states.
- `tests/golden.py`, `tests/golden_hashes.json`, `tests/test_golden.py` (new): 90 cases. Every
  dashboard tab and variant, every JSON endpoint (including report, history, healthz, llms.txt,
  OpenAPI) and all four MCP tools, in three scenarios (normal, degraded with fetch failures and
  stale data, two enabled venues). Hashes were captured on the untouched code before the
  refactor, then the refactor was done; the test passes, so outputs are byte-identical.
- README "Tests and tooling": one paragraph on the adapter interface, the contract suite and the
  golden test.

### Decisions

- Status rule: `not_listed` only when the adapter says the venue does not list the market;
  `unavailable` when it is listed but there is no quote or the quote is stale (over 5 minutes).
  Stale counts as "could not be retrieved" because the app already treats stale data as unusable.
- Depth is the USD value of the fetched levels (50 levels per side today), not the whole book.
- Hyperliquid `list_markets` covers the main dex and `xyz` (the dexes the app already uses). Other
  HIP-3 dexes are not listed, matching the existing decision in `app/config.py`. Collateral token
  0 is reported as USDC; any other token as `TOKEN<n>` rather than guessed.
- The poller uses `registry.native_symbol` (class-level) instead of the adapter instance, so the
  existing duck-typed poller test doubles keep working unchanged.
- `MarketData` is not yet part of any public output (Phase 2 must not change outputs). It is the
  contract adapters are tested against and what later phases can expose additively.

### Tests

- 316 passed, 1 skipped. Baseline 283 plus 1 golden test plus 32 contract tests. No existing test
  changed. `ruff check .` clean.

### Not verified

- `list_markets` against the live venues was not run in tests (fixtures only). The live endpoints
  were reachable in Phase 0 and have the same shapes as the fixtures.
