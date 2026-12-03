"""Pagination discovery for career pages that are plain HTML.

Strategies, tried in order and then locked in once one works:

1. ``<link rel="next">`` / ``<a rel="next">``
2. an anchor whose text or aria-label says "next" (incl. ›, », →)
3. numbered pager links (``?page=2``, ``/jobs/page/2``) - follow the lowest
   numbered link we have not visited yet
4. blind increment of a ``/page/N`` path segment
5. blind increment of a known page/offset query parameter

The URL itself is never rewritten - a parameter is appended or incremented, so
whatever filters it carries are preserved. Every strategy is guarded by the
runner, which stops as soon as a page yields no job links it has not seen.
"""

from __future__ import annotations

import re
from typing import Callable
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup

from .utils import absolute, clean_text, get_query, set_query, strip_fragment

ARROWS = "›»→⟩❯>»▸▶"
NEXT_WORD = re.compile(r"^(next(\s+page)?|older|more|load more|show more)$", re.I)
NEXT_ATTR = re.compile(r"\bnext\b", re.I)
PAGE_PARAMS = ("page", "pg", "p", "pageNumber", "page_number", "pageIndex")
OFFSET_PARAMS = ("offset", "start", "from", "startrow", "skip")
PAGE_PATH = re.compile(r"/page/(\d+)(/|$)", re.I)


def is_next_label(label: str) -> bool:
    """True for 'Next', 'Next ›', '›', '»' - but not 'Learn more'."""
    stripped = label.strip()
    if not stripped:
        return False
    core = stripped.strip(ARROWS + " \t ").strip()
    if core:
        return bool(NEXT_WORD.match(core))
    return True  # arrows only


def has_disabled_next(soup: BeautifulSoup) -> bool:
    """True when the pager renders a greyed-out 'Next' - i.e. this is the last page.

    Without this, the blind increment strategies below would happily invent
    ``?page=4`` on a three-page board and keep going until `max_pages`.
    """
    for element in soup.find_all(attrs={"class": True}):
        classes = " ".join(element.get("class") or []).lower()
        if "next" not in classes:
            continue
        if "disabled" in classes or element.get("aria-disabled") == "true":
            return True

    for element in soup.find_all(["span", "button", "li"]):
        label = clean_text(element.get_text())
        if not is_next_label(label):
            continue
        classes = " ".join(element.get("class") or []).lower()
        if (
            element.name != "li"  # a bare non-link "Next" is an inert control
            or "disabled" in classes
            or element.get("aria-disabled") == "true"
        ) and not element.find("a", href=True):
            return True
    return False


def _next_by_rel(soup: BeautifulSoup, base: str) -> str:
    for tag in soup.find_all(["link", "a"], rel=True):
        rels = tag.get("rel") or []
        if any(r.lower() == "next" for r in rels):
            url = absolute(base, tag.get("href"))
            if url:
                return url
    return ""


def _next_by_text(soup: BeautifulSoup, base: str) -> str:
    for anchor in soup.find_all("a", href=True):
        label = clean_text(anchor.get_text()) or clean_text(anchor.get("aria-label"))
        classes = " ".join(anchor.get("class") or [])
        disabled = "disabled" in classes.lower() or anchor.get("aria-disabled") == "true"
        if disabled:
            continue
        if is_next_label(label) or NEXT_ATTR.search(classes) or NEXT_ATTR.search(
            anchor.get("aria-label") or ""
        ):
            url = absolute(base, anchor["href"])
            if url and strip_fragment(url) != strip_fragment(base):
                return url
    return ""


def _next_by_numbers(soup: BeautifulSoup, base: str, visited: set[str]) -> str:
    """Pick the lowest-numbered pager link we have not visited."""
    numbered: list[tuple[int, str]] = []
    for anchor in soup.find_all("a", href=True):
        label = clean_text(anchor.get_text())
        if not label.isdigit():
            continue
        url = absolute(base, anchor["href"])
        if url and strip_fragment(url) not in visited:
            numbered.append((int(label), url))
    if not numbered:
        return ""
    numbered.sort()
    return numbered[0][1]


def _next_by_param(url: str, page_index: int, per_page_guess: int) -> str:
    query = get_query(url)
    for name in PAGE_PARAMS:
        if name in query and query[name].isdigit():
            return set_query(url, **{name: int(query[name]) + 1})
    for name in OFFSET_PARAMS:
        if name in query and query[name].isdigit():
            return set_query(url, **{name: int(query[name]) + per_page_guess})
    # No pagination parameter present yet - introduce the most common one.
    if page_index == 0:
        return set_query(url, page=2)
    return ""


def _next_by_path(url: str) -> str:
    parts = urlparse(url)
    match = PAGE_PATH.search(parts.path)
    if not match:
        return ""
    new_path = (
        parts.path[: match.start()]
        + f"/page/{int(match.group(1)) + 1}"
        + (match.group(2) if match.group(2) == "/" else "")
    )
    return urlunparse(parts._replace(path=new_path))


class Paginator:
    """Yields successive page URLs for a listing page."""

    def __init__(self, start_url: str, max_pages: int = 50) -> None:
        self.start_url = start_url
        self.max_pages = max_pages
        self.visited: set[str] = set()
        self.strategy: str = ""

    def already_seen(self, url: str) -> bool:
        return strip_fragment(url) in self.visited

    def mark(self, url: str) -> None:
        self.visited.add(strip_fragment(url))

    def next_url(
        self,
        markup: str,
        current_url: str,
        page_index: int,
        per_page_guess: int = 10,
    ) -> str:
        soup = BeautifulSoup(markup, "lxml")
        strategies: list[tuple[str, Callable[[], str]]] = [
            ("rel-next", lambda: _next_by_rel(soup, current_url)),
            ("next-link", lambda: _next_by_text(soup, current_url)),
            ("numbered", lambda: _next_by_numbers(soup, current_url, self.visited)),
        ]
        # Only guess at URLs when the page has not told us we are at the end.
        if not has_disabled_next(soup):
            strategies += [
                ("path-increment", lambda: _next_by_path(current_url)),
                ("param-increment", lambda: _next_by_param(current_url, page_index, per_page_guess)),
            ]
        # Once a strategy works, keep using it so we do not zig-zag between pagers.
        if self.strategy:
            strategies.sort(key=lambda item: item[0] != self.strategy)

        for name, resolve in strategies:
            try:
                candidate = resolve()
            except Exception:  # a malformed pager should not kill the crawl
                continue
            if candidate and not self.already_seen(candidate):
                self.strategy = name
                return candidate
        return ""
