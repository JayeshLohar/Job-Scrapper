"""IBM careers (ibm.com/<locale>/careers/search).

The careers page is an Adobe CMS shell; the results come from IBM's own
Elasticsearch-backed search service:

    POST https://www-api.ibm.com/search/api/v2

The facets the user picked live in the page URL as repeated, indexed query
parameters::

    ?field_keyword_08[0]=Software Engineering
    &field_keyword_08[1]=Data & Analytics
    &field_keyword_05[0]=India

Values of the same facet are OR-ed (an Elasticsearch ``terms`` clause) and
different facets are AND-ed, which is what the website itself does.

The index stores the full job text in ``body`` - the ``description`` field is a
248-character teaser - so a complete posting comes back from the listing call
and no per-job request is needed.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlparse

from ..models import Job
from ..utils import clean_text
from .base import Adapter, Match

log = logging.getLogger(__name__)

API = "https://www-api.ibm.com/search/api/v2"
PAGE_LIMIT = 100

#: `field_keyword_08[0]` -> facet `field_keyword_08`, and plain `field_keyword_08`.
FACET_PARAM = re.compile(r"^(field_keyword_\d+)(?:\[\d*\])?$", re.I)

#: What the indexed facets mean, for the fields we map onto a Job.
FACET_CATEGORY = "field_keyword_08"  # "Software Engineering"
FACET_LEVEL = "field_keyword_18"  # "Professional" / "Entry Level"
FACET_LOCATION = "field_keyword_19"  # "Bangalore, IN"
FACET_EMPLOYER = "field_keyword_20"  # "(0063) IBM India Private Limited"

#: IBM's own level vocabulary, mapped onto ours. "Professional" says nothing
#: useful - almost every posting is one - so the title decides those.
LEVEL_TO_SENIORITY = {
    "entry level": "graduate",
    "internship": "intern",
    "executive": "director",
}

JOB_ID = re.compile(r"jobId=(\d+)", re.I)


class IBMAdapter(Adapter):
    name = "ibm"
    description = "IBM careers search API, offset-paginated, keeps URL facets"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parts = urlparse(url)
        host = parts.netloc.lower().removeprefix("www.")
        if not host.endswith("ibm.com") or "/careers" not in parts.path.lower():
            return None

        filters: dict[str, list[str]] = {}
        keyword = ""
        for name, value in parse_qsl(parts.query, keep_blank_values=False):
            hit = FACET_PARAM.match(name)
            if hit:
                filters.setdefault(hit.group(1), []).append(value)
            elif name.lower() in {"q", "keyword", "query"}:
                keyword = value
            else:
                log.debug("ignoring non-facet parameter %s=%s", name, value)

        if parts.query and not filters and not keyword:
            log.warning(
                "no IBM facets recognised in this URL - the whole board will be scraped"
            )
        # Key it `filters`, like every other adapter, so the CLI and the
        # `sources.filters` column pick it up without a special case.
        return Match(cls.name, {"filters": filters, "keyword": keyword})

    # ------------------------------------------------------------------ API

    def _filter_clauses(self) -> list[dict[str, Any]]:
        """One `terms` clause per facet: OR within a facet, AND across them."""
        return [
            {"terms": {facet: values}}
            for facet, values in sorted(self.params.get("filters", {}).items())
            if values
        ]

    def _search(self, offset: int, limit: int) -> dict[str, Any]:
        keyword = self.params.get("keyword") or ""
        must = [{"query_string": {"query": keyword}}] if keyword else []
        body = {
            "appId": "careers",
            "scopes": ["careers2"],
            "lang": "zz",
            "query": {"bool": {"must": must}},
            "post_filter": {"bool": {"must": self._filter_clauses()}},
            "size": limit,
            "from": offset,
            "sort": [{"_score": "desc"}, {"pageviews": "desc"}],
            # `body` is the full posting; `description` is only a teaser.
            "_source": [
                "_id", "title", "url", "description", "body", "language",
                FACET_CATEGORY, "field_keyword_17", FACET_LEVEL,
                FACET_LOCATION, FACET_EMPLOYER,
            ],
        }
        return self.fetcher.post_json(
            API,
            body,
            headers={"Origin": "https://www.ibm.com", "Referer": "https://www.ibm.com/"},
            allow_robots_override=True,
        )

    # ------------------------------------------------------------- crawling

    def _build(self, source: dict[str, Any]) -> Job:
        url = clean_text(source.get("url"))
        found = JOB_ID.search(url)
        level = clean_text(source.get(FACET_LEVEL)).lower()
        body = source.get("body") or source.get("description") or ""

        return Job(
            title=clean_text(source.get("title")),
            url=url,
            # The requisition id from the URL; the index hash is the fallback.
            job_id=found.group(1) if found else clean_text(source.get("_id")),
            location=clean_text(source.get(FACET_LOCATION)),
            department=clean_text(source.get(FACET_CATEGORY)),
            seniority=LEVEL_TO_SENIORITY.get(level, ""),
            description_text=clean_text(body),
            apply_url=url,
        )

    def fetch_jobs(self) -> Iterator[Job]:
        limit = min(self.options.page_size or PAGE_LIMIT, PAGE_LIMIT)
        offset, emitted, total = 0, 0, None
        consecutive_known = 0

        for _ in range(self.options.max_pages):
            payload = self._search(offset, limit)
            hits = (payload.get("hits") or {}).get("hits") or []
            if total is None:
                total = ((payload.get("hits") or {}).get("total") or {}).get("value")
                log.info("%s postings match this search", total)
            if not hits:
                return

            for hit in hits:
                source = {**(hit.get("_source") or {}), "_id": hit.get("_id")}
                job = self._build(source)
                if self.is_known(job.key()):
                    consecutive_known += 1
                    if self.should_stop_after(consecutive_known):
                        log.info(
                            "reached %d consecutive known postings - stopping early",
                            consecutive_known,
                        )
                        return
                    continue
                consecutive_known = 0

                yield self.finalize(job)
                emitted += 1
                if self.options.max_jobs and emitted >= self.options.max_jobs:
                    return

            offset += limit
            if total is not None and offset >= total:
                return

        # Falling out of the page loop means we hit `max_pages`, not the end
        # of the board - the caller must not treat this pass as complete.
        self.options.truncated = True
