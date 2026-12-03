"""Greenhouse job boards (boards.greenhouse.io / job-boards.greenhouse.io).

The public board API returns every posting in one response - descriptions
included - so there is nothing to paginate.
"""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, get_query, html_to_text, join_names
from .base import Adapter, Match

EMBED = re.compile(
    r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([a-z0-9_-]+)",
    re.I,
)
SKIP_TOKENS = {"embed", "job_board", "jobs", "api", "v1", "boards"}


class GreenhouseAdapter(Adapter):
    name = "greenhouse"
    description = "Greenhouse board API (single request, no pagination)"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parts = urlparse(url)
        host = parts.netloc.lower().removeprefix("www.")
        if "greenhouse.io" in host:
            segments = [s for s in parts.path.split("/") if s and s.lower() not in SKIP_TOKENS]
            token = segments[0] if segments else clean_text(get_query(url).get("for"))
            if token:
                return Match(cls.name, {"token": token, "eu": ".eu." in host})

        if markup:
            hit = EMBED.search(markup)
            if hit and hit.group(1).lower() not in SKIP_TOKENS:
                return Match(
                    cls.name,
                    {"token": hit.group(1), "eu": ".eu.greenhouse.io" in markup},
                    confidence=0.9,
                )
        return None

    def fetch_jobs(self) -> Iterator[Job]:
        token = self.params["token"]
        host = "boards-api.eu.greenhouse.io" if self.params.get("eu") else "boards-api.greenhouse.io"
        content = "true" if self.options.fetch_details else "false"
        payload = self.fetcher.get_json(
            f"https://{host}/v1/boards/{token}/jobs?content={content}",
            allow_robots_override=True,
        )

        for item in payload.get("jobs", []):
            body = item.get("content") or ""
            metadata = {
                clean_text(m.get("name")): m.get("value")
                for m in item.get("metadata") or []
                if isinstance(m, dict)
            }
            yield self.finalize(
                Job(
                    title=clean_text(item.get("title")),
                    url=clean_text(item.get("absolute_url")),
                    job_id=str(item.get("id") or ""),
                    location=clean_text((item.get("location") or {}).get("name")),
                    department=join_names(item.get("departments") or []),
                    posted_at=clean_text(item.get("first_published") or item.get("updated_at")),
                    description_html=body,
                    description_text=html_to_text(body),
                    apply_url=clean_text(item.get("absolute_url")),
                )
            )
