"""Optional headless-browser renderer for JS-driven career pages.

Only imported when ``--render`` is passed, so Playwright stays an optional
dependency. Besides rendering, it handles the two pagination styles that have
no URL to follow: "Load more" buttons and infinite scroll.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

LOAD_MORE = re.compile(r"load more|show more|view more|see more|more jobs|more results", re.I)


class BrowserRenderer:
    """Renders a URL to HTML after the page has settled."""

    def __init__(
        self,
        wait_ms: int = 2000,
        expand_clicks: int = 20,
        scrolls: int = 10,
        headless: bool = True,
        timeout_ms: int = 45000,
    ) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - depends on install
            raise RuntimeError(
                "--render needs Playwright:\n"
                "    pip install playwright && playwright install chromium"
            ) from exc

        self.wait_ms = wait_ms
        self.expand_clicks = expand_clicks
        self.scrolls = scrolls
        self.timeout_ms = timeout_ms
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=headless)
        self._context = self._browser.new_context(viewport={"width": 1440, "height": 1000})

    def render(self, url: str) -> str:
        page = self._context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=self.wait_ms * 2)
            except Exception:
                pass
            page.wait_for_timeout(self.wait_ms)
            self._expand(page)
            return page.content()
        finally:
            page.close()

    def _expand(self, page) -> None:
        """Click "load more" until it disappears, then scroll for lazy loaders."""
        for index in range(self.expand_clicks):
            button = None
            for candidate in page.query_selector_all("button, a, [role=button]"):
                try:
                    label = (candidate.inner_text() or "").strip()
                except Exception:
                    continue
                if label and LOAD_MORE.search(label) and candidate.is_visible():
                    button = candidate
                    break
            if button is None:
                break
            try:
                button.click()
                log.debug("clicked load-more #%d", index + 1)
                page.wait_for_timeout(self.wait_ms)
            except Exception:
                break

        previous_height = 0
        for _ in range(self.scrolls):
            page.mouse.wheel(0, 20000)
            page.wait_for_timeout(min(self.wait_ms, 1200))
            height = page.evaluate("document.body.scrollHeight")
            if height == previous_height:
                break
            previous_height = height

    def close(self) -> None:
        for closer in (self._context.close, self._browser.close, self._pw.stop):
            try:
                closer()
            except Exception:
                pass

    def __enter__(self) -> "BrowserRenderer":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
