"""Every public surface renders exactly as captured in tests/golden_hashes.json.

Proves refactors change no output: dashboard pages, JSON API, MCP tools, report, llms.txt and
OpenAPI, on fixture data at a fixed time, in a normal, a degraded and a two-venue scenario.
Intended output changes regenerate the hashes (python -m tests.golden --write) and are recorded
in docs/HANDOFF.md.
"""

import json

from tests.golden import HASHES, collect


def test_every_surface_matches_the_golden_hashes():
    want = json.loads(HASHES.read_text())
    got = collect()
    assert set(got) == set(want)
    diff = sorted(k for k in want if got[k] != want[k])
    assert not diff, f"{len(diff)} outputs changed: {diff[:10]}"
