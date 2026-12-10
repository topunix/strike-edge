"""Headless Chromium check of the htmx partial loads on the dashboard.

Usage: python scripts/check_htmx.py http://127.0.0.1:8000

Verifies, against a running server:
- the venue freshness pills are replaced by server content on every partial load: tab switch,
  side switch, period preset, form submit, and browser back (each pill's text is overwritten
  with a sentinel before the action and must come back from the server after it);
- every partial load is one request to "/" and nothing else (no separate freshness requests),
  with at most one request in flight during sequential use;
- after many partial navigations: one fee change sends exactly one request (no duplicate
  handlers), typing in a number field sends none, no timers are left polling (setInterval), and
  the page still has exactly one #results and one #pills;
- hx-push-url updates the address bar, and back and forward load the page fresh from the
  server (htmx keeps no local snapshot, so a restored page never shows old freshness);
- with JavaScript off, the same links and the form still work as plain full-page navigation.

Exits non-zero with a list of problems.
"""

from __future__ import annotations

import sys

from check_layout import launch  # same browser lookup as the layout check
from playwright.sync_api import Page, sync_playwright

SENTINEL = "SENTINEL-OLD"
COUNT_TIMERS = """
(() => {
  window.__intervals = 0;
  const si = window.setInterval;
  window.setInterval = function () { window.__intervals += 1; return si.apply(this, arguments); };
})();
"""


class Net:
    """Requests the page makes, and the most that were in flight at once."""

    def __init__(self, page: Page, base: str) -> None:
        self.base = base
        self.log: list[tuple[str, dict]] = []
        self.inflight = 0
        self.max_inflight = 0
        page.on("request", self._start)
        page.on("requestfinished", self._end)
        page.on("requestfailed", self._end)

    def _start(self, req) -> None:
        if req.url.startswith(self.base) and "/static/" not in req.url:
            self.log.append((req.url[len(self.base) :], dict(req.headers)))
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)

    def _end(self, req) -> None:
        if req.url.startswith(self.base) and "/static/" not in req.url:
            self.inflight -= 1

    def take(self) -> list[tuple[str, dict]]:
        out, self.log = self.log, []
        return out


def poison_pills(page: Page) -> None:
    page.evaluate(
        "s => document.querySelectorAll('#pills .ago').forEach(e => { e.textContent = s; })",
        SENTINEL,
    )


def pills_fresh(page: Page) -> bool:
    texts = page.locator("#pills .ago").all_text_contents()
    return bool(texts) and all(SENTINEL not in t and "ago" in t for t in texts)


def run(base: str) -> list[str]:
    problems: list[str] = []

    def check(ok: bool, what: str) -> None:
        if not ok:
            problems.append(what)

    with sync_playwright() as p:
        browser = launch(p)
        page = browser.new_page()
        page.add_init_script(COUNT_TIMERS)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        net = Net(page, base)
        page.goto(base + "/?tab=opps", wait_until="networkidle")
        check(page.evaluate("typeof window.htmx") == "object", "htmx did not load (SRI or path)")
        net.take()

        def partial(action, label: str, expect_url: str | None = None) -> None:
            poison_pills(page)
            with page.expect_response(lambda r: r.url.startswith(base + "/?")):
                action()
            page.wait_for_load_state("networkidle")
            reqs = net.take()
            check(len(reqs) == 1, f"{label}: {len(reqs)} requests, expected 1: {reqs}")
            if reqs:
                h = reqs[0][1]
                check(h.get("hx-request") == "true", f"{label}: not an htmx request")
            check(pills_fresh(page), f"{label}: freshness pills not updated")
            check(page.locator("#pills").count() == 1, f"{label}: duplicate #pills")
            check(page.locator("#results").count() == 1, f"{label}: duplicate #results")
            if expect_url:
                check(expect_url in page.url, f"{label}: URL {page.url} lacks {expect_url}")

        def history_step(go) -> None:
            """Back or forward: htmx reloads the page from the server; wait for it to load."""
            with page.expect_event("load"):
                go()
            page.wait_for_load_state("networkidle")

        partial(lambda: page.click("nav.tabs >> text=Cheapest to hold"), "tab switch", "tab=hold")
        partial(lambda: page.click(".seg >> text=Short"), "side switch", "side=short")
        partial(lambda: page.click(".seg >> text=1 month"), "period preset", "hours=720")
        partial(lambda: page.click("nav.tabs >> text=Only on Strike"), "tab switch 2", "tab=only")
        partial(lambda: page.click("nav.tabs >> text=Move to Strike?"), "switch tab", "tab=switch")
        partial(lambda: page.click("nav.tabs >> text=Two-leg opportunities"), "back to opps")

        # browser back: a fresh full page from the server (no local snapshot), pills fresh
        for i, want in enumerate(("tab=switch", "tab=only")):
            poison_pills(page)
            history_step(page.go_back)
            reqs = net.take()
            check(len(reqs) == 1, f"back {i}: {len(reqs)} requests, expected 1")
            if reqs:
                h = reqs[0][1]
                check("hx-request" not in h, f"back {i}: expected a full page load: {h}")
            check(want in page.url, f"back {i}: URL {page.url} lacks {want}")
            cur = page.locator('nav.tabs a[aria-current="page"]').inner_text()
            check(
                (want == "tab=only") == cur.startswith("Only on Strike"),
                f"back {i}: tab shown is {cur!r}",
            )
            check(pills_fresh(page), f"back {i}: freshness pills not updated")
            check(page.locator("#pills").count() == 1, f"back {i}: duplicate #pills")
        partial(lambda: page.click("nav.tabs >> text=Two-leg opportunities"), "after back")

        # many more partial navigations, then look for duplicated behavior
        for _ in range(5):
            for t in ("Cheapest to hold", "Only on Strike", "Two-leg opportunities"):
                partial(lambda t=t: page.click(f"nav.tabs >> text={t}"), f"loop {t}")
        history_step(page.go_back)
        history_step(page.go_forward)
        check("tab=opps" in page.url, f"forward: URL {page.url}")
        check(len(net.take()) == 2, "back and forward: expected one request each")

        poison_pills(page)
        with page.expect_response(lambda r: r.url.startswith(base + "/?")):
            page.select_option("form.controls select[name=fee]", "maker")
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(500)  # any duplicate handler would fire a second request by now
        reqs = net.take()
        check(
            len(reqs) == 1,
            f"fee change: {len(reqs)} requests, expected 1 (duplicate handlers?): {[r[0] for r in reqs]}",
        )
        check("fee=maker" in page.url, "fee change: URL not updated")
        check(pills_fresh(page), "fee change: freshness pills not updated")

        page.fill("form.controls input[name=notional]", "")
        page.type("form.controls input[name=notional]", "25000", delay=40)
        page.wait_for_timeout(600)
        check(not net.take(), "typing in the size field sent requests")
        partial(lambda: page.press("form.controls input[name=notional]", "Enter"), "Enter submit")
        check("notional=25000" in page.url, "Enter submit: URL not updated")
        check("$25,000" in page.locator("#cheapest").inner_text(), "Enter submit: block stale")

        check(page.evaluate("window.__intervals") == 0, "a polling interval was created")
        check(net.max_inflight <= 1, f"{net.max_inflight} requests were in flight at once")
        check(not errors, f"page errors: {errors}")

        # JavaScript off: plain links and the form still work
        ctx = browser.new_context(java_script_enabled=False)
        nojs = ctx.new_page()
        nojs.goto(base + "/?tab=opps")
        nojs.click("nav.tabs >> text=Cheapest to hold")
        check("tab=hold" in nojs.url, "no JS: tab link did not navigate")
        check("<html" in nojs.content() and nojs.locator("#pills").count() == 1, "no JS: no page")
        nojs.fill("form.controls input[name=notional]", "30000")
        nojs.click("form.controls button[type=submit]")
        check("notional=30000" in nojs.url, "no JS: form did not submit")
        ctx.close()
        browser.close()
    return problems


if __name__ == "__main__":
    probs = run(sys.argv[1].rstrip("/"))
    for line in probs:
        print("PROBLEM:", line)
    print("htmx checks passed" if not probs else f"{len(probs)} problems")
    sys.exit(1 if probs else 0)
