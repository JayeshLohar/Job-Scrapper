"""Recruitee boards (<org>.recruitee.com)."""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, format_salary, html_to_text
from .base import Adapter, Match

EMBED = re.compile(r"([A-Za-z0-9-]+)\.recruitee\.com", re.I)


class RecruiteeAdapter(Adapter):
    name = "recruitee"
    description = "Recruitee offers API (single request)"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        host = urlparse(url).netloc.lower()
        if host.endswith(".recruitee.com"):
            return Match(cls.name, {"org": host.split(".")[0]})
        if markup:
            hit = EMBED.search(markup)
            if hit:
                return Match(cls.name, {"org": hit.group(1)}, confidence=0.9)
        return None

    def fetch_jobs(self) -> Iterator[Job]:
        org = self.params["org"]
        payload = self.fetcher.get_json(
            f"https://{org}.recruitee.com/api/offers/", allow_robots_override=True
        )

        for item in payload.get("offers", []):
            if item.get("status") not in (None, "published"):
                continue
            location = clean_text(
                item.get("location")
                or ", ".join(
                    clean_text(item.get(k)) for k in ("city", "country") if clean_text(item.get(k))
                )
            )
            body = (item.get("description") or "") + (item.get("requirements") or "")
            salary = item.get("salary") if isinstance(item.get("salary"), dict) else {}
            yield self.finalize(
                Job(
                    title=clean_text(item.get("title") or item.get("position")),
                    url=clean_text(item.get("careers_url")),
                    job_id=str(item.get("id") or ""),
                    location=location,
                    department=clean_text(item.get("department")),
                    employment_type=clean_text(
                        item.get("employment_type_code") or item.get("category_code")
                    ),
                    salary=format_salary(
                        salary.get("min"),
                        salary.get("max"),
                        salary.get("currency"),
                        salary.get("period"),
                    ),
                    posted_at=clean_text(item.get("published_at") or item.get("created_at")),
                    description_html=body,
                    description_text=html_to_text(body),
                    apply_url=clean_text(
                        item.get("careers_apply_url") or item.get("careers_url")
                    ),
                )
            )
