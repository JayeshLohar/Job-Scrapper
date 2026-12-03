"""Polite HTTP client: retries, per-host rate limiting, robots.txt, disk cache."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.robotparser as robotparser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 jobscraper/1.0"
)


class RobotsDisallowed(RuntimeError):
    """Raised when robots.txt forbids a URL and --respect-robots is on."""


class Fetcher:
    def __init__(
        self,
        delay: float = 1.0,
        timeout: float = 30.0,
        retries: int = 3,
        user_agent: str = DEFAULT_UA,
        respect_robots: bool = True,
        cache_dir: str | Path | None = None,
    ) -> None:
        self.delay = delay
        self.timeout = timeout
        self.user_agent = user_agent
        self.respect_robots = respect_robots
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, robotparser.RobotFileParser | None] = {}

        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.9"}
        )
        retry = Retry(
            total=retries,
            backoff_factor=1.0,
            status_forcelist=(408, 429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST", "HEAD"}),
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_maxsize=16)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    # ---------------------------------------------------------------- robots

    def _robots_for(self, url: str) -> robotparser.RobotFileParser | None:
        parts = urlparse(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            parser = robotparser.RobotFileParser()
            parser.set_url(f"{root}/robots.txt")
            try:
                resp = self.session.get(f"{root}/robots.txt", timeout=self.timeout)
                if resp.status_code >= 400:
                    self._robots[root] = None  # no robots.txt => allowed
                    return None
                parser.parse(resp.text.splitlines())
                self._robots[root] = parser
            except requests.RequestException:
                self._robots[root] = None
        return self._robots[root]

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parser = self._robots_for(url)
        if parser is None:
            return True
        return parser.can_fetch(self.user_agent, url)

    def crawl_delay(self, url: str) -> float:
        parser = self._robots_for(url) if self.respect_robots else None
        if parser is None:
            return self.delay
        try:
            declared = parser.crawl_delay(self.user_agent)
        except Exception:  # pragma: no cover - stdlib edge cases
            declared = None
        return max(self.delay, float(declared or 0))

    # ----------------------------------------------------------------- cache

    def _cache_path(self, method: str, url: str, body: Any) -> Path | None:
        if not self.cache_dir:
            return None
        key = hashlib.sha1(
            f"{method}|{url}|{json.dumps(body, sort_keys=True, default=str)}".encode()
        ).hexdigest()
        return self.cache_dir / f"{key}.txt"

    # --------------------------------------------------------------- request

    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        wait = self.crawl_delay(url) - (time.monotonic() - self._last_hit.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last_hit[host] = time.monotonic()

    def request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        allow_robots_override: bool = False,
    ) -> str:
        """Return the response body as text, or raise."""
        if not allow_robots_override and not self.allowed(url):
            raise RobotsDisallowed(url)

        cache_path = self._cache_path(method, url, json_body)
        if cache_path and cache_path.exists():
            log.debug("cache hit %s", url)
            return cache_path.read_text(encoding="utf-8")

        self._throttle(url)
        log.debug("%s %s", method, url)
        resp = self.session.request(
            method, url, json=json_body, headers=headers, timeout=self.timeout
        )
        resp.raise_for_status()
        text = resp.text
        if cache_path:
            cache_path.write_text(text, encoding="utf-8")
        return text

    def get_text(self, url: str, **kwargs: Any) -> str:
        return self.request("GET", url, **kwargs)

    def get_json(self, url: str, **kwargs: Any) -> Any:
        headers = {"Accept": "application/json", **(kwargs.pop("headers", None) or {})}
        return json.loads(self.request("GET", url, headers=headers, **kwargs))

    def post_json(self, url: str, body: Any, **kwargs: Any) -> Any:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            **(kwargs.pop("headers", None) or {}),
        }
        return json.loads(
            self.request("POST", url, json_body=body, headers=headers, **kwargs)
        )

    def head_ok(self, url: str) -> bool:
        """Cheap probe used by ATS detection."""
        try:
            self._throttle(url)
            resp = self.session.get(url, timeout=self.timeout, stream=True)
            resp.close()
            return resp.status_code < 400
        except requests.RequestException:
            return False
