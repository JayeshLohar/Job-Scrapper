"""Small text / URL helpers used across adapters."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

_WS = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def clean_text(value: Any) -> str:
    """Collapse whitespace, keep paragraph breaks."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = html.unescape(text).replace("\xa0", " ")
    text = _WS.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return _BLANK_LINES.sub("\n\n", text).strip()


def html_to_text(markup: str | None) -> str:
    """Render a description HTML blob as readable plain text."""
    if not markup:
        return ""
    # Some APIs (Greenhouse) return HTML that is itself entity-escaped.
    if "<" not in markup and "&lt;" in markup:
        markup = html.unescape(markup)
    soup = BeautifulSoup(markup, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "tr"]):
        block.append("\n")
    return clean_text(soup.get_text())


def absolute(base: str, href: str | None) -> str:
    if not href:
        return ""
    href = href.strip()
    if href.startswith(("mailto:", "tel:", "javascript:", "#")):
        return ""
    return urljoin(base, href)


#: `\?`, `\&`, `\=` ... - what a shell leaves behind when a URL is both
#: backslash-escaped and quoted. Inside quotes the backslashes are literal, so
#: they end up in the URL and silently break every query parameter.
_SHELL_ESCAPED = re.compile(r"\\([?&=;#%$!*'\"()\[\]{}<>|~ ])")


def normalise_url(url: str) -> str:
    """Undo shell escaping and stray whitespace in a pasted URL."""
    return _SHELL_ESCAPED.sub(r"\1", (url or "").strip().strip("'\""))


def strip_fragment(url: str) -> str:
    parts = urlparse(url)
    return urlunparse(parts._replace(fragment=""))


def same_site(a: str, b: str) -> bool:
    ha, hb = urlparse(a).netloc.lower(), urlparse(b).netloc.lower()
    ha, hb = ha.removeprefix("www."), hb.removeprefix("www.")
    return ha == hb


def get_query(url: str) -> dict[str, str]:
    return dict(parse_qsl(urlparse(url).query, keep_blank_values=True))


def set_query(url: str, **params: Any) -> str:
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in params.items():
        if value is None:
            query.pop(key, None)
        else:
            query[key] = str(value)
    return urlunparse(parts._replace(query=urlencode(query)))


_DATE_PREFIX = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DATE_SLASH = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")


def to_iso_date(value: Any) -> str:
    """Normalise the many date shapes boards emit to plain YYYY-MM-DD.

    "2026-08-21T04:00:00+00:00", "2026-08-21", "2026-08-21T04:00:00.123Z" all
    become "2026-08-21", so the column sorts and compares correctly.
    """
    text = clean_text(value)
    if not text:
        return ""
    match = _DATE_PREFIX.search(text)
    if match:
        return match.group(0)
    slash = _DATE_SLASH.search(text)
    if slash:  # assume US-style month/day/year, the common case on job boards
        month, day, year = slash.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return ""


def epoch_ms_to_iso(value: Any) -> str:
    """Lever/Workday hand out millisecond epochs; render them as ISO-8601 UTC."""
    try:
        millis = int(value)
    except (TypeError, ValueError):
        return clean_text(value)
    if millis <= 0:
        return ""
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).isoformat(
        timespec="seconds"
    )


def first(*values: Any) -> str:
    """First non-empty value, cleaned."""
    for value in values:
        text = clean_text(value)
        if text:
            return text
    return ""


def join_names(items: Iterable[Any], key: str | None = None) -> str:
    """Flatten a list of dicts/strings (departments, offices, ...) into 'A, B'."""
    out: list[str] = []
    for item in items or []:
        if isinstance(item, dict):
            value = item.get(key) if key else (item.get("name") or item.get("label"))
        else:
            value = item
        value = clean_text(value)
        if value and value not in out:
            out.append(value)
    return ", ".join(out)


def format_salary(
    minimum: Any = None,
    maximum: Any = None,
    currency: Any = None,
    interval: Any = None,
) -> str:
    """Render a compensation range as e.g. '120000 - 160000 USD / year'."""
    parts: list[str] = []
    lo, hi = clean_text(minimum), clean_text(maximum)
    if lo and hi and lo != hi:
        parts.append(f"{lo} - {hi}")
    elif lo or hi:
        parts.append(lo or hi)
    if not parts:
        return ""
    if currency:
        parts.append(clean_text(currency).upper())
    if interval:
        parts.append(f"/ {clean_text(interval).lower()}")
    return " ".join(parts)
