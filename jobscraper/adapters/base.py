"""Adapter contract.

An adapter knows how to turn one careers-page URL into a stream of `Job`s.
`match()` is a pure function of the URL (plus, optionally, the landing page
HTML) so detection never costs an extra request when the URL is unambiguous.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

from ..http import Fetcher
from ..models import Job


@dataclass
class Options:
    max_pages: int = 50
    max_jobs: int = 0  # 0 = unlimited
    fetch_details: bool = True
    page_size: int = 100
    #: job keys already in the database for this company
    known_keys: set[str] = field(default_factory=set)
    #: skip those instead of re-fetching their detail pages
    skip_known: bool = True
    #: stop the crawl after this many consecutive known postings (0 = never).
    #: Useful on boards sorted newest-first: once we reach jobs we already have,
    #: everything below is older and also already stored.
    stop_after_known: int = 0
    #: written by the adapter, read by the runner for the run summary
    skipped: int = 0
    #: every job key the board actually listed this run, including skipped ones,
    #: so the runner can tell which stored postings have disappeared
    seen_keys: set[str] = field(default_factory=set)
    #: set when an adapter stopped at `max_pages` rather than at the end of the
    #: board - the run then proves nothing about postings it never reached
    truncated: bool = False


@dataclass
class Match:
    """What an adapter learned from the URL, e.g. the board token."""

    adapter: str
    params: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0


class Adapter:
    name = "base"
    #: human-readable note shown by `probe`
    description = ""

    def __init__(
        self,
        fetcher: Fetcher,
        company: str,
        source_url: str,
        params: dict[str, Any] | None = None,
        options: Options | None = None,
    ) -> None:
        self.fetcher = fetcher
        self.company = company
        self.source_url = source_url
        self.params = params or {}
        self.options = options or Options()

    # ------------------------------------------------------------- detection

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        """Return a Match if this adapter handles `url`, else None."""
        raise NotImplementedError

    # -------------------------------------------------------------- crawling

    def fetch_jobs(self) -> Iterator[Job]:
        raise NotImplementedError

    # --------------------------------------------------------------- helpers

    def finalize(self, job: Job) -> Job:
        job.source = job.source or self.name
        job.source_url = self.source_url
        job.company = job.company or self.company
        return job

    def is_known(self, key: str) -> bool:
        """True if this posting is already stored, so we can skip the detail
        request entirely rather than fetching and discarding it."""
        if not key:
            return False
        self.options.seen_keys.add(key)
        if self.options.skip_known and key in self.options.known_keys:
            self.options.skipped += 1
            return True
        return False

    def should_stop_after(self, consecutive_known: int) -> bool:
        limit = self.options.stop_after_known
        return bool(limit) and consecutive_known >= limit
