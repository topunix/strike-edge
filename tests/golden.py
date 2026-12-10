"""Golden outputs: every public surface rendered on fixture data at a fixed time.

`collect()` returns {case name: sha256 of the response body}. tests/golden_hashes.json holds the
hashes captured before a refactor; tests/test_golden.py asserts they are unchanged.

Regenerate only when an output change is intended, and say why in docs/HANDOFF.md:
    python -m tests.golden --write
Show which cases differ from the stored hashes:
    python -m tests.golden
Write every body to DIR as well, to diff two versions of the code:
    python -m tests.golden --dump DIR
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

from mcp import Client

from app.config import HYPERLIQUID, OKX, Settings
from app.mcp import build_mcp_server
from tests.helpers import WED_NOON_UTC, build_state

HASHES = Path(__file__).parent / "golden_hashes.json"
NOW = WED_NOON_UTC

WEB = [
    "/",
    "/?tab=all",
    "/?tab=unranked",
    "/?tab=opps&unverified=1&hours=24",
    "/?tab=hold&side=long",
    "/?tab=hold&side=short&hours=24&fee=maker&notional=50000",
    "/?tab=only",
    "/?tab=switch",
    "/?tab=switch&symbol=ETH-USD&side=short&from=hyperliquid",
    "/?tab=switch&symbol=XAU-USD&side=long&from=okx&hours=720",
    "/report",
]
API = [
    "/api/v1/snapshot",
    "/api/v1/snapshot?notional=500000&hours=168",
    "/api/v1/opportunities",
    "/api/v1/opportunities?hours=168&fee_mode=maker&include_unverified=true",
    "/api/v1/opportunities?symbol=ETH&direction=long_other_short_strike&min_net_usd=-5",
    "/api/v1/holding-cost?symbol=BTC-USD&side=long",
    "/api/v1/holding-cost?symbol=XAU&side=short&hours=720&fee_mode=maker",
    "/api/v1/holding-cost?symbol=NIGHT-USD&side=long",
    "/api/v1/switch?symbol=ETH-USD&side=long&from_venue=hyperliquid",
    "/api/v1/switch?symbol=sol&side=short&from_venue=okx&hours=720&notional=50000",
    "/api/v1/report",
    "/api/v1/history?symbol=BTC-USD&days=7",
    "/api/v1/markets",
    "/healthz",
    "/llms.txt",
    "/openapi.json",
]
MCP = [
    ("get_opportunities", {"hours": 168}),
    ("get_holding_cost", {"symbol": "ETH-USD", "side": "short", "hours": 168}),
    ("get_report", {"symbol": "SOL"}),
    ("get_switch_estimate", {"symbol": "BTC", "side": "long", "from_venue": "okx"}),
]


def degraded_state():
    """Fixture state with fetch failures: OKX lost ETH, Hyperliquid stale, a few books missing."""
    st = build_state(NOW)
    st.quotes[OKX].pop("ETH-USD")
    st.quotes[HYPERLIQUID] = {
        s: replace(q, source_ts_ms=NOW - 10 * 60_000) for s, q in st.quotes[HYPERLIQUID].items()
    }
    for key in [k for k in st.books if k[1] in ("SOL-USD", "XRP-USD")]:
        del st.books[key]
    st.record_error(OKX, "ReadTimeout: ", NOW - 30_000)
    return st


SCENARIOS = {
    "base": lambda: {},
    "degraded": lambda: {"state": degraded_state()},
    "two_venues": lambda: {"settings": Settings(enabled_venues=("strike", "okx"))},
}


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def _mcp(server, tool, args) -> str:
    async with Client(server) as client:
        res = await client.call_tool(tool, args)
    return json.dumps(res.structured_content, sort_keys=True)


def collect(dump: Path | None = None) -> dict[str, str]:
    """Hash every case. With `dump`, also write each body to a file there for diffing."""
    from tests.test_web import make

    out: dict[str, str] = {}

    def keep(key: str, text: str) -> None:
        if dump is not None:
            name = hashlib.sha1(key.encode()).hexdigest()[:10]
            (dump / f"{name}.txt").write_text(f"{key}\n{text}")

    for name, kw in SCENARIOS.items():
        app, c = make(**kw())
        for path in WEB + API:
            r = c.get(path)
            out[f"{name} {path}"] = f"{r.status_code} {_h(r.text)}"
            keep(f"{name} {path}", r.text)
        server = build_mcp_server(app.state.ctx)
        for tool, args in MCP:
            text = asyncio.run(_mcp(server, tool, args))
            key = f"{name} mcp:{tool} {json.dumps(args, sort_keys=True)}"
            out[key] = _h(text)
            keep(key, text)
    return out


def main(argv: list[str]) -> int:
    import logging

    logging.getLogger("httpx").setLevel(logging.WARNING)
    dump = None
    if "--dump" in argv:  # python -m tests.golden --dump DIR
        dump = Path(argv[argv.index("--dump") + 1])
        dump.mkdir(parents=True, exist_ok=True)
    got = collect(dump)
    if "--write" in argv:
        HASHES.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        print(f"wrote {len(got)} hashes to {HASHES}")
        return 0
    want = json.loads(HASHES.read_text())
    diff = sorted(k for k in set(got) | set(want) if got.get(k) != want.get(k))
    for k in diff:
        print("DIFF", k)
    print(f"{len(diff)} of {len(want)} cases differ")
    return 1 if diff else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
