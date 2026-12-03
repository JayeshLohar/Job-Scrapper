"""Fallback adapter for career pages that are not a recognised ATS.

Walks the listing page, collects candidate job links, follows the pager, and
opens each posting to extract details (JSON-LD first, DOM heuristics second).
Optionally renders pages with a headless browser for JS-driven boards.
"""

from __future__ import annotations

import logging
import re
from typing import Iterator
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from ..extract import job_from_html, looks_like_job_page
from ..models import Job
from ..pagination import Paginator
from ..utils import absolute, clean_text, same_site, strip_fragment
from .base import Adapter, Match

log = logging.getLogger(__name__)

# A job URL almost always ends in a slug or id after a job-ish segment.
JOB_HREF = re.compile(
    r"(?:/|[?&])"
    r"(jobs?|careers?|positions?|openings?|vacanc(?:y|ies)|opportunit(?:y|ies)|"
    r"roles?|requisitions?|postings?|gh_jid|jobid|job_id|jvi|o|j)"
    r"(?:/|=|%2F)"
    r"([\w%.+-]{2,})",
    re.I,
)
JOB_CONTAINER = re.compile(
    r"job|position|opening|vacanc|listing|role|opportunit|career|posting", re.I
)
NOT_A_JOB = re.compile(
    r"/(login|signin|sign-in|register|privacy|cookie|terms|about|contact|blog|news|"
    r"press|search|faq|benefits|culture|life-at|why-|team$|apply-?now$)|"
    r"\.(pdf|jpe?g|png|gif|svg|zip|docx?)$",
    re.I,
)
LOCATION_HINT = re.compile(r"location|city|office|place|region|country|geo", re.I)
DEPT_HINT = re.compile(r"department|team|category|function|discipline", re.I)


class GenericAdapter(Adapter):
    name = "generic"
    description = "HTML crawler with pagination heuristics + JSON-LD extraction"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        return Match(cls.name, {}, confidence=0.1)  # always the last resort

    # ------------------------------------------------------------ link scan

    def _candidate_links(self, soup: BeautifulSoup, page_url: str) -> list[tuple[str, Tag]]:
        seen: dict[str, Tag] = {}

        def consider(anchor: Tag) -> None:
            url = strip_fragment(absolute(page_url, anchor.get("href")))
            if not url or url in seen:
                return
            if not same_site(url, page_url):
                return
            if NOT_A_JOB.search(urlparse(url).path):
                return
            if strip_fragment(url) == strip_fragment(page_url):
                return
            seen[url] = anchor

        for anchor in soup.find_all("a", href=True):
            if JOB_HREF.search(anchor["href"]):
                consider(anchor)

        # Anything inside an element that calls itself a job/listing card.
        for container in soup.find_all(attrs={"class": JOB_CONTAINER}) + soup.find_all(
            attrs={"id": JOB_CONTAINER}
        ):
            for anchor in container.find_all("a", href=True):
                if clean_text(anchor.get_text()):
                    consider(anchor)

        return list(seen.items())

    def _job_from_listing(self, url: str, anchor: Tag) -> Job:
        """Best-effort record built from the listing row alone."""
        title = clean_text(anchor.get_text()) or clean_text(anchor.get("aria-label"))
        row = anchor
        for _ in range(3):  # climb to the card that wraps the row
            if row.parent is None:
                break
            row = row.parent

        def hinted(pattern: re.Pattern[str]) -> str:
            for node in row.find_all(attrs={"class": pattern}):
                text = clean_text(node.get_text())
                if text and text != title and len(text) < 120:
                    return text
            return ""

        return Job(
            title=title,
            url=url,
            location=hinted(LOCATION_HINT),
            department=hinted(DEPT_HINT),
            source=self.name,
        )

    # -------------------------------------------------------------- crawling

    def _render(self, url: str) -> str:
        renderer = self.params.get("renderer")
        if renderer is not None:
            return renderer.render(url)
        return self.fetcher.get_text(url)

    def fetch_jobs(self) -> Iterator[Job]:
        paginator = Paginator(self.source_url, self.options.max_pages)
        page_url = self.source_url
        seen_jobs: set[str] = set()
        emitted = 0

        for page_index in range(self.options.max_pages):
            paginator.mark(page_url)
            log.info("page %d: %s", page_index + 1, page_url)
            try:
                markup = self._render(page_url)
            except Exception as exc:
                log.warning("failed to load %s: %s", page_url, exc)
                return

            soup = BeautifulSoup(markup, "lxml")
            candidates = self._candidate_links(soup, page_url)
            fresh = [(u, a) for u, a in candidates if u not in seen_jobs]
            log.info("  %d links, %d new", len(candidates), len(fresh))

            if not fresh:
                log.info("  no new postings on this page - stopping")
                return

            for url, anchor in fresh:
                seen_jobs.add(url)
                job = self._job_from_listing(url, anchor)
                # No requisition id here, so the key is derived from the URL.
                if self.is_known(job.key()):
                    log.debug("already stored, skipping %s", url)
                    continue

                if self.options.fetch_details:
                    try:
                        detail_markup = self._render(url)
                    except Exception as exc:
                        log.debug("  detail failed %s: %s", url, exc)
                        detail_markup = ""
                    if detail_markup:
                        if not looks_like_job_page(detail_markup):
                            log.debug("  not a job page, skipping %s", url)
                            continue
                        detailed = job_from_html(detail_markup, url)
                        # Listing values win only where the detail page is silent.
                        for field_name in ("title", "location", "department", "employment_type"):
                            if not getattr(detailed, field_name):
                                setattr(detailed, field_name, getattr(job, field_name))
                        job = detailed
                        job.source = self.name

                if not job.is_usable():
                    continue

                yield self.finalize(job)
                emitted += 1
                if self.options.max_jobs and emitted >= self.options.max_jobs:
                    return

            next_url = paginator.next_url(
                markup, page_url, page_index, per_page_guess=max(len(candidates), 1)
            )
            if not next_url:
                log.info("  no further pages (strategy: %s)", paginator.strategy or "none")
                return
            page_url = next_url

        # Falling out of the page loop means we hit `max_pages`, not the end
        # of the board - the caller must not treat this pass as complete.
        self.options.truncated = True
