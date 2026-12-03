"""Lever boards (jobs.lever.co/<token>) - paginated via skip/limit."""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, epoch_ms_to_iso, format_salary, html_to_text
from .base import Adapter, Match

EMBED = re.compile(r"jobs\.(?:eu\.)?lever\.co/([a-z0-9_-]+)", re.I)


class LeverAdapter(Adapter):
    name = "lever"
    description = "Lever postings API, paginated with skip/limit"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parts = urlparse(url)
        host = parts.netloc.lower().removeprefix("www.")
        if host.endswith("lever.co"):
            segments = [s for s in parts.path.split("/") if s]
            if segments:
                return Match(cls.name, {"token": segments[0], "eu": host.startswith("jobs.eu.")})
        if markup:
            hit = EMBED.search(markup)
            if hit:
                return Match(cls.name, {"token": hit.group(1), "eu": False}, confidence=0.9)
        return None

    def fetch_jobs(self) -> Iterator[Job]:
        token = self.params["token"]
        api = "api.eu.lever.co" if self.params.get("eu") else "api.lever.co"
        limit = min(self.options.page_size or 100, 100)
        skip = 0
        emitted = 0

        for _ in range(self.options.max_pages):
            batch = self.fetcher.get_json(
                f"https://{api}/v0/postings/{token}?mode=json&limit={limit}&skip={skip}",
                allow_robots_override=True,
            )
            if not isinstance(batch, list) or not batch:
                return

            for item in batch:
                categories = item.get("categories") or {}
                salary = item.get("salaryRange") or {}
                body_html = item.get("description", "") + "".join(
                    f"<h3>{clean_text(section.get('text'))}</h3>{section.get('content', '')}"
                    for section in item.get("lists") or []
                )
                body_html += item.get("additional", "") or ""
                location = clean_text(categories.get("location"))
                all_locations = categories.get("allLocations") or []
                if len(all_locations) > 1:
                    location = " | ".join(clean_text(loc) for loc in all_locations)

                yield self.finalize(
                    Job(
                        title=clean_text(item.get("text")),
                        url=clean_text(item.get("hostedUrl")),
                        job_id=clean_text(item.get("id")),
                        location=location,
                        department=clean_text(
                            categories.get("department") or categories.get("team")
                        ),
                        employment_type=clean_text(categories.get("commitment")),
                        salary=format_salary(
                            salary.get("min"),
                            salary.get("max"),
                            salary.get("currency"),
                            salary.get("interval"),
                        ),
                        posted_at=epoch_ms_to_iso(item.get("createdAt")),
                        description_html=body_html,
                        description_text=clean_text(item.get("descriptionPlain"))
                        or html_to_text(body_html),
                        apply_url=clean_text(item.get("applyUrl")),
                    )
                )
                emitted += 1
                if self.options.max_jobs and emitted >= self.options.max_jobs:
                    return

            if len(batch) < limit:
                return
            skip += limit

        # Falling out of the page loop means we hit `max_pages`, not the end
        # of the board - the caller must not treat this pass as complete.
        self.options.truncated = True
