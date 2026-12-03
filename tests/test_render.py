"""Headless-browser tests: "Load more" and infinite scroll.

Skipped unless Playwright + Chromium are installed:
    pip install playwright && playwright install chromium
"""

from __future__ import annotations

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import playwright.sync_api  # noqa: F401

    HAVE_PLAYWRIGHT = True
except ImportError:
    HAVE_PLAYWRIGHT = False

from jobscraper.http import Fetcher  # noqa: E402
from jobscraper.runner import CompanyConfig, scrape_company  # noqa: E402

# Renders 5 cards, then 5 more per "Load more" click, up to 15 - after which
# the button removes itself. Exactly the shape that has no URL to follow.
LOAD_MORE_PAGE = """<html><body>
<ul id="jobs"></ul>
<button id="more">Load more</button>
<script>
let shown = 0;
function add() {
  const list = document.getElementById('jobs');
  for (let i = 0; i < 5; i++) {
    const li = document.createElement('li');
    li.className = 'job-card';
    li.innerHTML = '<a href="/careers/job/' + (shown + i) + '">Engineer ' +
                   (shown + i) + '</a><span class="job-location">Pune</span>';
    list.appendChild(li);
  }
  shown += 5;
  if (shown >= 15) document.getElementById('more').remove();
}
add();
document.getElementById('more').addEventListener('click', add);
</script></body></html>"""

INFINITE_SCROLL_PAGE = """<html><body>
<div style="height:2000px"></div>
<ul id="jobs"></ul>
<script>
let shown = 0;
function add() {
  if (shown >= 12) return;
  const list = document.getElementById('jobs');
  for (let i = 0; i < 4; i++) {
    const li = document.createElement('li');
    li.className = 'job-card';
    li.innerHTML = '<a href="/careers/job/' + (shown + i) + '">Engineer ' + (shown + i) + '</a>';
    list.appendChild(li);
  }
  shown += 4;
  const pad = document.createElement('div');
  pad.style.height = '1500px';
  document.body.appendChild(pad);
}
add();
window.addEventListener('scroll', add);
</script></body></html>"""

DETAIL = """<html><body>
<h1>Engineer {id}</h1>
<div class="job-description"><p>Apply now. Responsibilities: ship things.
Qualifications: experience. Employment type: Full-time. {filler}</p></div>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if path == "/load-more":
            body = LOAD_MORE_PAGE
        elif path == "/infinite":
            body = INFINITE_SCROLL_PAGE
        elif path.startswith("/careers/job/"):
            body = DETAIL.format(id=path.rsplit("/", 1)[1], filler="Detail. " * 40)
        else:
            self.send_error(404)
            return
        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@unittest.skipUnless(HAVE_PLAYWRIGHT, "Playwright not installed")
class TestRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from jobscraper.browser import BrowserRenderer

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.renderer = BrowserRenderer(wait_ms=400, scrolls=8)

    @classmethod
    def tearDownClass(cls):
        cls.renderer.close()
        cls.server.shutdown()
        cls.server.server_close()

    def scrape(self, path):
        config = CompanyConfig(url=f"{self.base}{path}", name="Testco", render=True)
        return scrape_company(config, Fetcher(delay=0, respect_robots=False), self.renderer)

    def test_static_fetch_sees_only_the_first_batch(self):
        """Without a browser the JS-built list is invisible - the baseline."""
        markup = Fetcher(delay=0, respect_robots=False).get_text(f"{self.base}/load-more")
        self.assertNotIn("Engineer 0", markup)

    def test_load_more_button_is_clicked_until_gone(self):
        result = self.scrape("/load-more")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.jobs), 15)

    def test_infinite_scroll_is_exhausted(self):
        result = self.scrape("/infinite")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.jobs), 12)


if __name__ == "__main__":
    unittest.main(verbosity=2)
