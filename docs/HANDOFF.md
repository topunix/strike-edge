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

## Phase 3: Automatic market discovery

### What changed

- `app/discovery.py` (new): fetches each venue's listing through the Phase 2 `list_markets`
  method, normalizes every Strike market to `BASE-USD` and matches it on each other venue.
  Matching rules, in order:
  1. A reviewed non-match (`NO_MATCH` in `app/config.py`) wins: NAS100 is not Hyperliquid
     `xyz:XYZ100` (a different index).
  2. A reviewed ambiguity (`REVIEWED_AMBIGUOUS`) is reported with the live candidates:
     SKHYNIX on Hyperliquid (`xyz:SKHX`, `xyz:SKHY`).
  3. Candidates must be perpetual, active, linear, with quote and settlement in USD, USDT or USDC.
  4. Venue naming comes from a reviewed alias table (`VENUE_ALIASES`: XAU to GOLD, WTI to CL,
     SP500 to US500, NAS100 to US100 and so on). No suffix stripping: LIT does not match LITE.
  5. Hyperliquid dex: crypto on the main dex, reviewed TradFi on `xyz`, unreviewed on either.
     A `k`-prefixed 1000x contract alone is reported ambiguous, not matched.
  6. Several candidates that differ only in settlement currency resolve by a fixed preference
     (USDT, USDC, USD). Anything else with more than one candidate is ambiguous and not used.
- Statuses: `matched`, `not_listed`, `ambiguous`, `listing_failed`, mapped onto the three data
  states (available, not_listed, unavailable). A failed listing keeps the last good native id
  for that venue; with none, the venue is `listing_failed` (unavailable), never `not_listed`.
  If Strike's own listing fails, the current map stays in use.
- `app/config.py`: the hand-built symbol tables became a 31-row `_LAST_KNOWN` fallback (verified
  identical to the old `SYMBOL_MAP` in native ids, notes, ticker-only flags, asset classes and
  order). `MarketMap` gained `asset_class_hint`, `unreviewed` and `unresolved`. Nine new markets
  were reviewed and added to `ASSET_CLASS`: AAVE, DOGE, ENA, LIT, SUI, UNI (crypto), AMD, INTC,
  MSTR (us_equity).
- `app/runtime.py`: discovery runs at startup before the first poll and then hourly. The new map
  replaces the engine's map in one assignment and is pushed to the adapters, poller and
  backfiller; the report cache is cleared.
- `app/engine.py`: `unresolved(m)`; `strike_only` leaves out markets whose match is unknown on an
  enabled venue (they may well be listed there).
- `GET /api/v1/markets` (new, additive): per market and venue, `match` (how discovery matched),
  `status` (data state), native id, candidates, reason and source timestamp; computed counts;
  venue errors; skipped Strike markets.
- Hardcoded counts and lists removed from copy: README ("today all 31" and the Symbol map
  paragraph with "31 / 28 / 10 / 18" and the six-name list), `docs/DEMO.md` (six-name list),
  `/llms.txt` (six-name list, now computed from the live map) and the `include_unverified`
  OpenAPI description ("CXMT, DRAM, ..."). MCP tool descriptions had no market lists.
- Only on Strike tab: a note names markets with no competitor whose match is unknown, with the
  reason. It renders nothing when there are none, so the page is unchanged today.
- `/llms.txt`: endpoint 7 is now `/api/v1/markets`; healthz moved to 8 and MCP to 9.

### Live result (2026-12-10, read only)

- Strike lists 41 markets (not 34 as in the prompt). All 41 discovered, none skipped.
- 10 new since the fixtures: AAVE, AMD, DOGE, ENA, INTC, LIT, MSTR, SUI, UNI match on both
  venues; ANT matches only `xyz:ANT` on Hyperliquid.
- Every one of the 31 last-known matches is reproduced with the same native ids.
- One ambiguous match: SKHYNIX on Hyperliquid. No market without a competitor.
- Ticker-only now: ANT, CXMT, DRAM, MINIMAX, SPCX, UNITREE, ZHIPU.

### Decisions

- Reviewed versus unreviewed. A new Strike market whose base is not in the reviewed table is
  matched by listings but flagged ticker-only (Low confidence, out of default rankings) until a
  person reviews it. Discovery can find a same-named listing; it cannot prove it is the same
  underlying. The nine reviewed bases were checked against live mark prices (within 1%).
- ANT stays unreviewed: the only listing is `xyz:ANT` (price about 118) and the underlying could
  not be identified.
- USD, USDT and USDC are all treated as USD-pegged quotes. Strike's live `exchangeInfo` reports
  margin asset USD while the fixtures and config comments say USDT; both count as USD-pegged,
  so matching does not depend on which is right. Not changed in config comments.
- The 31-row last-known map stays as a fallback so the app works when Strike's listing is down
  at startup, and so the fixture-based tests keep their 31 markets. Tests that count 31 test the
  fixtures, not copy.
- Discovery runs hourly: Strike adds markets rarely and the listings are cheap single calls.
- Markets are sorted alphabetically after discovery (the venue's listing order is not stable).
- The last-known fallback reports SKHYNIX ambiguous with its reason but no candidates, because
  candidates are only known from a live listing.

### Intended output changes (golden hashes regenerated)

- `/openapi.json`: the new path and schemas, and the reworded `include_unverified` description.
- `/llms.txt`: the new endpoint entry and renumbering. The computed ticker-only line is
  byte-identical to the old text on the fixture data.
- Every other surface (90 cases minus these 6) is byte-identical to Phase 2. `/api/v1/markets`
  was added to the golden set (93 cases) so Phases 4 and 5 prove it stays unchanged.
- Test edits, both intended: `tests/test_rename.py` now asserts the computed-count README
  sentence instead of "today all 31", and the quickstart has 8 curl lines (was 7).
  `tests/test_live_smoke.py` compares against discovery instead of a typed 31.

### Tests

- 354 passed, 2 skipped (both live). Phase 2 was 316 passed, 1 skipped. New: 24 in
  `tests/test_discovery.py` (match, not listed, failed fetch, ambiguous symbol, aliases, suffix
  look-alikes, settlement preference, inverse and inactive contracts, reviewed non-match, 1000x
  variant, failed Strike listing, unreviewed hint), 14 in `tests/test_markets.py` (endpoint,
  three data states, disabled venue, runtime refresh adding a market, failed venue listing,
  failed Strike listing, Only-tab note, computed llms copy), 1 new live test.
- Live tests run with `RUN_LIVE=1`: 2 passed.
- `ruff check` and `ruff format --check` on `app` and `tests` clean.

### Not verified

- The hourly loop was not run for an hour; its body (`refresh_markets`) is tested directly.
- What Strike's web app does with a brand-new market's URL was not checked (Phase 4 topic).
- The `xyz:ANT` underlying is unknown.

## Phase 4: Action-first homepage

### What changed

- New block "Where Strike is cheapest right now" (`app/templates/_cheapest.html`), shown directly
  under the page title on every dashboard tab except "Move to Strike?" (that tab has its own
  inputs and its own Strike-first answer). The historical headline and the rest of the page
  follow unchanged.
- `app/web.py` `cheapest_now()`: for each compared market it calls `engine.holding_cost` with the
  user's notional, hours, side and fee mode, the same result behind "Cheapest to hold" and
  `/api/v1/holding-cost`. It does not rank anything itself: it reads the engine's `best` and,
  for the "next cheapest" column, applies the existing `calc.best_worst_for_direction` to the
  other venues. Rows are ordered by how much cheaper the winner is than the next venue.
- Each Strike win has an "Open on Strike" button to that market. Up to 6 rows, then a link to
  "Cheapest to hold" for the rest.
- A count line always shows how many markets each venue wins (for example, live on 2026-12-10
  for a $10,000 long held 1 week: Strike 7, Hyperliquid 11, OKX 15 of 33). Strike's losses are
  visible at the top, not only its wins.
- If Strike wins nothing: "Right now Strike is not the cheapest venue for any long at this size
  and period." plus up to 6 markets with their cheapest venue (button: Compare, to the hold tab).
- `Settings.market_url(base)` and `STRIKE_MARKET_URL` in `app/config.py`.
- README "What it shows" gained a bullet; the `STRIKE_REFERRAL_CODE` row says "Open on Strike"
  links never carry a code. CSS: a wide-screen grid for the new rows.

### Decisions

- What counts as a win. Strike must be strictly cheaper than every other venue with usable data
  (fresh, funding present, enough depth at the size). A tie counts for no venue (the engine's
  `min` would otherwise pick Strike, which is listed first). A market where only one venue has
  usable data counts for no venue: there is nothing to beat.
- Ticker-only matches follow the same rule as "Cheapest to hold": out by default, in with
  `unverified=1`. Low-confidence wins are shown with their Low badge, not hidden; hiding them
  would favor no one but would hide data, and the badge already says how far to trust them.
- "Show the best venue instead" is read as: for the same settings, list where each market is
  cheapest, with that venue named. There is no per-market link for Hyperliquid or OKX (not in
  scope, and Phase 7 owns outbound venue links), so the button goes to the full comparison.
- URL state: the block reads notional, hours, fee, side and tab from the existing controls and
  writes no new parameters. Its links use the existing `c.qs()`, so state is kept.

### Strike market links and builder codes (research)

- Strike's docs describe no web URL per market. Its own site navigation links `/trade/btc` and
  `/trade/btc?long=btc&short=eth`, and the Next.js build manifest has a `/trade/[token]` route.
  On 2026-12-10 every one of the 41 live markets was fetched at `/trade/<lower-case base>` and the
  server-rendered page named the right market. An unknown token silently falls back to BTC-USD,
  so a renamed market would open BTC; the hourly discovery only lists markets Strike lists.
- The URL is a constant on a fixed host (`v2.strikefinance.org`), base URL-quoted, not an env
  var: request targets stay on fixed hosts, and a route change is a one-line code change.
- Builder codes: Strike's docs describe them only for API order flow (an `X-Builder-Fee-Bps`
  header on `POST /v2/order` after a wallet-signed approval, maximum 100 bps). Nothing in the
  docs attaches a builder code to a link. Per the prompt, no builder code was added; the plain
  link ships.
- Referral codes: "Open on Strike" links carry no referral code even when `STRIKE_REFERRAL_CODE`
  is set. The existing "Trade on Strike" buttons keep their current behavior (flag 4 in Phase 0
  still applies to them). Labeled, geo-filtered referral links are Phase 7.

### Output changes (golden hashes regenerated)

- 30 of 93 golden cases changed: every dashboard page except the switch tab. In each, the diff
  against Phase 3 is a single added hunk (the new section, plus the intro split in two) and no
  removed lines. JSON API, MCP tools, report, llms.txt, OpenAPI and the switch tab are
  byte-identical.
- Test edit, intended: `test_break_even_is_on_every_card_including_mobile` in `tests/test_web.py`
  scanned every card on the page; it now skips the new block, whose cards have no break-even.

### Tests

- 368 passed, 2 skipped (live). Phase 3 was 354 passed. New: 14 in `tests/test_cheapest.py`
  (position on the page, wins equal an independent engine check for both sides, ordering, URL
  state with a non-default size, period, fee, side and tab, link format with no referral code,
  URL quoting, Strike wins nothing, switch tab, no comparable data, ties, single-venue markets,
  margin against the next venue not the worst, venue counts, ticker-only rule).
- `scripts/check_layout.py` against a local server on live data: passed (375px and 1280px, no
  overflow). Screenshots were checked by eye.
- `ruff check` and `ruff format --check` clean.

### Not verified

- The screenshots in `docs/screenshots` were not regenerated, so the README home screenshot
  predates the new block.
- Whether Strike's `/trade/<base>` route is stable is not documented; it was observed only.

## Phase 5: Re-land htmx partial loads

### History

- `9471cec` "Swap only the results region for homepage controls via htmx" (2026-10-23) and its
  revert `52cb13b` 30 minutes later. The cause: the venue freshness pills live in the header in
  `base.html`, outside `#results`. Partial swaps replaced only `#results`, so the pills kept the
  values from the first full page load. There is no client-side ticker or polling; the pills are
  server-rendered, so nothing else could update them.

### What changed

- Re-applied `9471cec` on top of Phases 3 and 4: its region diff applied cleanly (one hunk with
  fuzz) to the current template. `_results.html` holds the swappable region; `index.html`
  includes it; HX-Request (not a history restore) gets the partial; `Vary: HX-Request,
  HX-History-Restore-Request`; every in-region `/?` link keeps a plain `href` and gains
  `hx-get`, `hx-target`, `hx-swap`, `hx-push-url`; `hx-sync="this:replace"` on `#results`
  aborts a request that is overtaken; the region dims while a request is in flight. The original
  commit's test changes were carried over.
- The Phase 4 block and the report headline line moved inside `#results`, so they follow the
  controls on every swap. The headline line's wrapper is now `section.report-line` (it had no
  styles of its own); the page title and lede stay outside.
- Fix, by out-of-band swap: `_pills.html` (one template for the header and for partials, with
  `id="pills"`). Every partial response ends with the pills marked `hx-swap-oob="true"`, so
  htmx replaces the header pills with values computed in the same request as the numbers.
- htmx 2.0.4 is vendored at `app/static/vendor/htmx-2.0.4.min.js` (from the npm registry
  tarball; its sha384 equals the SRI hash the original commit pinned) with its 0BSD license,
  instead of loading from the unpkg CDN.
- History: `<meta name="htmx-config">` sets `historyCacheSize: 0` and
  `refreshOnHistoryMiss: true`. Browser back and forward therefore reload the page from the
  server instead of restoring a local snapshot (which would show old freshness).
- Scripts moved from the end of `<body>` to `<head>` with `defer` (same execution order).
- Forms trigger on `submit, change from:find select` (the original had `from:select`, which binds
  to every select on the page, not only the form's own).
- `scripts/check_htmx.py` (new): the headless Chromium check below. README "Tests and tooling"
  documents it and the progressive enhancement.

### Decisions

- Out-of-band swap rather than a re-initialized ticker. There is no ticker to re-initialize, and
  adding one would mean timers, extra requests and the duplicate-interval risk the prompt warns
  about. The OOB pills come in the same response as the numbers, so they cannot disagree with
  them and cost no extra request.
- Back and forward reload rather than htmx's server restore (`HX-History-Restore-Request`).
  While testing, two quick back or forward steps sent two restore requests outside `hx-sync`,
  and whichever answered last won, so the page could show a different view from the address
  bar. A browser reload is serialized by the browser and always fresh. Cost: one full page load
  per back or forward step. The server still honors `HX-History-Restore-Request` with a full
  page, as before.
- Scripts in `<head>`: htmx's server history restore swaps the whole `<body>`, which would re-run
  any scripts in it and duplicate handlers. With reloads this path is no longer used, but the
  move keeps it safe if the config changes.

### Verification in headless Chromium (`scripts/check_htmx.py`)

Run against a local server on live data, 5 runs in a row, all passed. Each action first
overwrites every pill's text with a sentinel, then requires server text back. Checked:
- tab switch, side switch, period preset, Enter in the size field, fee select change, back
  (twice) and forward: pills updated every time, one `#pills` and one `#results` in the page;
- one request to `/` per action and nothing else (no separate freshness requests), never more
  than one request in flight;
- after 15 more partial navigations plus back and forward: a fee change sends exactly one
  request (no duplicate handlers), typing a number sends none, no `setInterval` was ever created,
  no page errors;
- with JavaScript off, tab links and the form work as full-page navigation.
Negative control: with the OOB pills removed, the check fails on every step ("freshness pills
not updated"), which is the original regression.

Note: the app's inbound limit (60 requests a minute per client) applies to page loads too.
Back-to-back runs from one machine hit it (htmx does not swap a 429), so the 5-run test used a
local server with the limit raised through `create_app(rate_limit_per_minute=...)`. A single run
makes about 30 requests and passes under the default limit.

### Output changes (golden hashes regenerated)

- 33 of 93 cases changed: every dashboard page and the 3 report pages (through `base.html`).
  For all 33, the visible text and the list of link targets, in order, are identical to Phase 4;
  only markup changed (htmx attributes, `id="pills"`, the region wrapper, scripts in `<head>`,
  the config meta). JSON API, MCP tools, llms.txt and OpenAPI are byte-identical.
- Test edits, intended: the original commit's two regex relaxations in `tests/test_switch.py`;
  its "one source of truth" assertion in `tests/test_web.py` now splits the OOB pills from the
  region and checks they match the header of a full page.

### Tests

- 376 passed, 2 skipped (live). Phase 4 was 368. New: the original commit's 3 htmx tests and 5
  more (vendored file matches its SRI and no third-party script host, scripts not in `<body>`,
  history config, Phase 4 block inside the region, form triggers).
- `scripts/check_layout.py` against the local server: passed.
- `ruff check .` and `ruff format --check` on `app`, `tests`, `scripts` clean.

### Not verified

- Browsers other than Chromium.
- Behavior on Render (CDN or proxy caching of HTML with `Vary`); no deploy was made.

## Pre-push checks (after Phase 5)

Requested before pushing: three checks, new README screenshots, one commit. Nothing pushed or
deployed.

### 1. Vendored htmx

- `app/static/vendor/htmx-2.0.4.min.js` is htmx **2.0.4**, unmodified.
- SHA-256 `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447`, identical to:
  - `dist/htmx.min.js` in the npm tarball `htmx.org-2.0.4.tgz`. The tarball's sha512 matches the
    registry's published `dist.integrity`
    (`sha512-HLxMCdfXDOJirs3vBZl/ZLoY+c7PfM4Ahr2Ad4YXh6d22T5ltbTXFFkpx9Tgb2vvmWFMbIc3LqN2ToNkZJvyYQ==`);
  - the GitHub release asset `v2.0.4/htmx.min.js`;
  - `https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js`.
- Its sha384 equals the SRI hash the original commit pinned
  (`sha384-HGfztofotfshcF7+8n44JQL2oJmowVChPTg48S+jvZoztPfvwD79OC/LTtG6dMp+`).
  `htmx-LICENSE.txt` is byte-identical to the package's `LICENSE` (0BSD).
- No restore was needed. The file contains no em dash, so the repo-wide guard tests
  (`test_no_em_dashes_in_repo_text_files` in `tests/test_web.py`, `repo_text_files()` in
  `tests/test_rename.py`) pass without an exemption. I did not add one, because your rule
  applied only if the file had been modified. Note: those guards do scan `app/static/vendor`, so
  a future htmx version containing an em dash or the old product name would fail them. Exempting
  the vendor folder then is the right fix, not editing the file.

### 2. Vary on partial responses

- Only `GET /` returns a partial for HX-Request (`is_partial_request` in `app/web.py`; no other
  route reads the header). It sends `Vary: HX-Request, HX-History-Restore-Request` on every
  response: full page, partial and history restore.
- Checked all 6 tabs, with an invalid query value, times the 3 header combinations, times
  `Accept-Encoding` identity and gzip (36 responses): all carry both values. GZipMiddleware appends
  `Accept-Encoding` to the existing header instead of replacing it. `CacheMiddleware` caches only
  `/api/v1/*`, so no HTML is cached server-side. `/report` never returns a partial.
- Already covered by `test_home_htmx_partial_vs_full_page_and_vary`; no change was needed, so no
  test was added.

### 3. STRIKE_REFERRAL_CODE on main (report only, nothing changed)

Read in exactly one place: `app/config.py:247` on main (`Settings.from_env`,
`e.get("STRIKE_REFERRAL_CODE") or None`). It is used in exactly one function, `Settings.trade_url()`
(`app/config.py:262-265`). That function returns
`https://v2.strikefinance.org/referral/accept?code=<CODE>` when the variable is set, otherwise
`https://v2.strikefinance.org`. `render.yaml:17` declares it with `sync: false` (set in the Render
dashboard, not in the repo).

Every place that uses `trade_url()` on main:
- Dashboard, every "Trade on Strike" button (via `"trade_url"` in `common()`, `app/web.py:202`):
  - top two-leg opportunity cards (`_macros.html:53`, `opp_row`);
  - "Cheapest to hold" cards (`index.html:133`);
  - "Move to Strike?" result (`index.html:239`);
  - "Only on Strike" cards (`index.html:299`).
- JSON API `trade_url` field (`app/api.py`):
  - every row of `/api/v1/opportunities`, ranked and unranked (`to_opportunity`, line 261);
  - every market in `/api/v1/snapshot` (line 323);
  - `/api/v1/switch` (`switch_data`, line 595).
- MCP tools, through the same functions: `get_opportunities` and `get_switch_estimate`.
- Not affected: `/api/v1/holding-cost`, `/api/v1/report`, `/api/v1/history`, `get_holding_cost`,
  `get_report`, `/report`, llms.txt. The captured examples in `app/examples/*.json` show the plain
  URL.
- No referral label, disclosure or geo filter exists on main.
- Live check, a read-only GET on 2026-12-10 04:33 UTC: `https://strike-edge.onrender.com/api/v1/snapshot`
  returned `trade_url` `https://v2.strikefinance.org` for every market. All 25 Strike links on
  `/?tab=hold` were plain. So no code is set in production right now.
- This branch changes none of this. The Phase 4 "Open on Strike" links never carry a code.
- Related observation, not changed: on "Cheapest to hold" every card shows a primary "Trade on
  Strike" button, including cards where another venue is cheapest (as on main). Worth
  reviewing with the Phase 7 link work.

### Screenshots

- All 8 files in `docs/screenshots` were regenerated with `scripts/check_layout.py`. They were
  taken against a local server on live data after the 30-day backfill finished (119 of 119 jobs),
  at 375px and 1280px. The layout check passed and each image was checked by eye.
- The README alt text for the mobile home shot now describes the new first screen.

### Tests

- 376 passed, 2 skipped (live). Unchanged from Phase 5. `ruff check .` clean.
