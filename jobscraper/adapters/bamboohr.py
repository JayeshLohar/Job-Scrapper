"""BambooHR career pages (<org>.bamboohr.com/careers)."""

from __future__ import annotations

import re
from typing import Any, Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, html_to_text
from .base import Adapter, Match

EMBED = re.compile(r"([A-Za-z0-9-]+)\.bamboohr\.com/(?:jobs|careers)", re.I)


class BambooHRAdapter(Adapter):
    name = "bamboohr"
    description = "BambooHR careers list endpoint (single request)"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        host = urlparse(url).netloc.lower()
        if host.endswith(".bamboohr.com"):
            return Match(cls.name, {"org": host.split(".")[0]})
        if markup:
            hit = EMBED.search(markup)
            if hit:
                return Match(cls.name, {"org": hit.group(1)}, confidence=0.9)
        return None

    def _detail(self, org: str, job_id: str) -> dict[str, Any]:
        try:
            payload = self.fetcher.get_json(
                f"https://{org}.bamboohr.com/careers/{job_id}/detail",
                allow_robots_override=True,
            )
        except Exception:
            return {}
        return (payload.get("result") or {}).get("jobOpening") or {}

    def fetch_jobs(self) -> Iterator[Job]:
        org = self.params["org"]
        payload = self.fetcher.get_json(
            f"https://{org}.bamboohr.com/careers/list", allow_robots_override=True
        )
        emitted = 0

        for item in payload.get("result", []):
            job_id = str(item.get("id") or "")
            if self.is_known(job_id):
                continue
            loc = item.get("location") or {}
            location = ", ".join(
                clean_text(loc.get(k))
                for k in ("city", "state", "country")
                if clean_text(loc.get(k))
            )
            info = self._detail(org, job_id) if self.options.fetch_details else {}
            body = info.get("description") or ""

            yield self.finalize(
                Job(
                    title=clean_text(item.get("jobOpeningName")),
                    url=f"https://{org}.bamboohr.com/careers/{job_id}",
                    job_id=job_id,
                    location=location,
                    department=clean_text(item.get("departmentLabel")),
                    employment_type=clean_text(item.get("employmentStatusLabel")),
                    salary=clean_text(item.get("compensation")),
                    posted_at=clean_text(item.get("datePosted") or info.get("datePosted")),
                    description_html=body,
                    description_text=html_to_text(body),
                    apply_url=f"https://{org}.bamboohr.com/careers/{job_id}",
                )
            )
            emitted += 1
            if self.options.max_jobs and emitted >= self.options.max_jobs:
                return
