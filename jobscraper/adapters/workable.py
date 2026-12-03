"""Workable boards (apply.workable.com/<org>)."""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, html_to_text
from .base import Adapter, Match

EMBED = re.compile(r"apply\.workable\.com/([A-Za-z0-9._-]+)", re.I)
SKIP = {"j", "api", "widget", "embed"}


class WorkableAdapter(Adapter):
    name = "workable"
    description = "Workable widget API (single request, includes descriptions)"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parts = urlparse(url)
        if "workable.com" in parts.netloc.lower():
            segments = [s for s in parts.path.split("/") if s and s.lower() not in SKIP]
            if segments:
                return Match(cls.name, {"org": segments[0]})
        if markup:
            hit = EMBED.search(markup)
            if hit and hit.group(1).lower() not in SKIP:
                return Match(cls.name, {"org": hit.group(1)}, confidence=0.9)
        return None

    def fetch_jobs(self) -> Iterator[Job]:
        org = self.params["org"]
        details = "true" if self.options.fetch_details else "false"
        payload = self.fetcher.get_json(
            f"https://apply.workable.com/api/v1/widget/accounts/{org}?details={details}",
            allow_robots_override=True,
        )

        for item in payload.get("jobs", []):
            location = ", ".join(
                clean_text(item.get(k))
                for k in ("city", "state", "country")
                if clean_text(item.get(k))
            )
            body = "".join(
                f"<h3>{label}</h3>{item.get(key)}"
                for label, key in (
                    ("Description", "description"),
                    ("Requirements", "requirements"),
                    ("Benefits", "benefits"),
                )
                if item.get(key)
            )
            yield self.finalize(
                Job(
                    title=clean_text(item.get("title")),
                    url=clean_text(item.get("url") or item.get("shortlink")),
                    job_id=clean_text(item.get("shortcode") or item.get("id")),
                    location=location,
                    department=clean_text(item.get("department")),
                    employment_type=clean_text(item.get("employment_type")),
                    posted_at=clean_text(item.get("published_on") or item.get("created_at")),
                    description_html=body,
                    description_text=html_to_text(body),
                    apply_url=clean_text(item.get("application_url") or item.get("url")),
                )
            )
