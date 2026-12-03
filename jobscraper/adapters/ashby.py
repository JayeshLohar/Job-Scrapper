"""Ashby job boards (jobs.ashbyhq.com/<org>)."""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, html_to_text
from .base import Adapter, Match

EMBED = re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9._-]+)", re.I)


class AshbyAdapter(Adapter):
    name = "ashby"
    description = "Ashby posting API (single request, no pagination)"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parts = urlparse(url)
        if parts.netloc.lower().removeprefix("www.").endswith("ashbyhq.com"):
            segments = [s for s in parts.path.split("/") if s]
            if segments:
                return Match(cls.name, {"org": segments[0]})
        if markup:
            hit = EMBED.search(markup)
            if hit:
                return Match(cls.name, {"org": hit.group(1)}, confidence=0.9)
        return None

    def fetch_jobs(self) -> Iterator[Job]:
        org = self.params["org"]
        payload = self.fetcher.get_json(
            f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true",
            allow_robots_override=True,
        )

        for item in payload.get("jobs", []):
            if item.get("isListed") is False:
                continue
            locations = [clean_text(item.get("location"))]
            locations += [
                clean_text(loc.get("location") if isinstance(loc, dict) else loc)
                for loc in item.get("secondaryLocations") or []
            ]
            location = " | ".join(dict.fromkeys(loc for loc in locations if loc))
            compensation = item.get("compensation") or {}
            body = item.get("descriptionHtml") or ""

            yield self.finalize(
                Job(
                    title=clean_text(item.get("title")),
                    url=clean_text(item.get("jobUrl")),
                    job_id=clean_text(item.get("id")),
                    location=location,
                    department=clean_text(item.get("department") or item.get("team")),
                    employment_type=clean_text(item.get("employmentType")),
                    salary=clean_text(compensation.get("compensationTierSummary")),
                    posted_at=clean_text(item.get("publishedAt")),
                    description_html=body,
                    description_text=clean_text(item.get("descriptionPlain")) or html_to_text(body),
                    apply_url=clean_text(item.get("applyUrl") or item.get("jobUrl")),
                )
            )
