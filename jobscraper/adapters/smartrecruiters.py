"""SmartRecruiters (careers.smartrecruiters.com/<Org>, jobs.smartrecruiters.com/<Org>).

Postings API is offset-paginated and reports `totalFound`.
"""

from __future__ import annotations

import re
from typing import Any, Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, html_to_text
from .base import Adapter, Match

API = "https://api.smartrecruiters.com/v1/companies"
EMBED = re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9._-]+)", re.I)


class SmartRecruitersAdapter(Adapter):
    name = "smartrecruiters"
    description = "SmartRecruiters postings API, offset-paginated"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parts = urlparse(url)
        if "smartrecruiters.com" in parts.netloc.lower():
            segments = [s for s in parts.path.split("/") if s]
            if segments:
                return Match(cls.name, {"org": segments[0]})
        if markup:
            hit = EMBED.search(markup)
            if hit:
                return Match(cls.name, {"org": hit.group(1)}, confidence=0.9)
        return None

    def _sections(self, org: str, posting_id: str) -> tuple[str, str]:
        """Return (html, apply_url) for one posting."""
        try:
            detail = self.fetcher.get_json(
                f"{API}/{org}/postings/{posting_id}", allow_robots_override=True
            )
        except Exception:
            return "", ""
        sections: dict[str, Any] = (detail.get("jobAd") or {}).get("sections") or {}
        chunks = []
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
            block = sections.get(key) or {}
            text = block.get("text")
            if text:
                chunks.append(f"<h3>{clean_text(block.get('title') or key)}</h3>{text}")
        return "".join(chunks), clean_text(detail.get("applyUrl"))

    def fetch_jobs(self) -> Iterator[Job]:
        org = self.params["org"]
        limit = min(self.options.page_size or 100, 100)
        offset, emitted = 0, 0

        for _ in range(self.options.max_pages):
            payload = self.fetcher.get_json(
                f"{API}/{org}/postings?limit={limit}&offset={offset}",
                allow_robots_override=True,
            )
            postings = payload.get("content") or []
            if not postings:
                return

            for item in postings:
                loc = item.get("location") or {}
                location = ", ".join(
                    clean_text(loc.get(k))
                    for k in ("city", "region", "country")
                    if clean_text(loc.get(k))
                )
                posting_id = clean_text(item.get("id"))
                if self.is_known(posting_id):
                    continue
                url = f"https://jobs.smartrecruiters.com/{org}/{posting_id}"
                body, apply_url = (
                    self._sections(org, posting_id) if self.options.fetch_details else ("", "")
                )

                yield self.finalize(
                    Job(
                        title=clean_text(item.get("name")),
                        url=url,
                        job_id=posting_id,
                        location=location,
                        department=clean_text(
                            (item.get("department") or {}).get("label")
                            or (item.get("function") or {}).get("label")
                        ),
                        employment_type=clean_text(
                            (item.get("typeOfEmployment") or {}).get("label")
                        ),
                        posted_at=clean_text(item.get("releasedDate")),
                        description_html=body,
                        description_text=html_to_text(body),
                        apply_url=apply_url or url,
                    )
                )
                emitted += 1
                if self.options.max_jobs and emitted >= self.options.max_jobs:
                    return

            offset += limit
            total = payload.get("totalFound")
            if total is not None and offset >= total:
                return

        # Falling out of the page loop means we hit `max_pages`, not the end
        # of the board - the caller must not treat this pass as complete.
        self.options.truncated = True
