"""Workday career sites (<tenant>.<dc>.myworkdayjobs.com/<locale>/<site>).

Workday's CXS endpoint is a POST with an explicit offset/limit, capped at 20
rows per call, and reports `total` so we know when to stop. Facets carried on
the registered URL are resolved into the ids Workday expects, so a board with
2,000 postings can be narrowed to the ones you actually want.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterator
from urllib.parse import urlparse

from ..models import Job
from ..utils import clean_text, get_query, html_to_text
from .base import Adapter, Match

log = logging.getLogger(__name__)

LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
PAGE_LIMIT = 20  # Workday rejects larger values

#: Path segments that are pages on a board, never the board itself.
NOT_A_SITE = {"login", "signin", "sign-in", "register", "apply", "job", "jobs",
              "search", "account", "candidate", "home", "task", "userhome"}
EMBED = re.compile(r"https?://([a-z0-9-]+\.[a-z0-9-]+\.myworkdayjobs\.com)/([^\s\"'<>]+)", re.I)

#: Readable names for Workday's facet parameters, so a registered URL can say
#: `?country=India&jobFamilyGroup=Technology` instead of carrying opaque ids.
FACET_ALIASES = {
    "country": "Location_Country",
    "location_country": "Location_Country",
    "state": "Location_Region_State_Province",
    "region": "Location_Region_State_Province",
    "jobarea": "jobFamilyGroup",
    "jobareas": "jobFamilyGroup",
    "jobfamilygroup": "jobFamilyGroup",
    "jobtype": "workerSubType",
    "workersubtype": "workerSubType",
    "schedule": "timeType",
    "timetype": "timeType",
    "remotetype": "remoteType",
}
SEARCH_PARAMS = {"q", "keyword", "keywords", "searchtext"}


def _parse(url: str) -> dict[str, Any] | None:
    parts = urlparse(url)
    host = parts.netloc.lower()
    if "myworkdayjobs.com" not in host:
        return None
    tenant = host.split(".")[0]
    segments = [s for s in parts.path.split("/") if s]
    segments = [s for s in segments if not LOCALE.match(s)]
    # Drop deep-link suffixes like /job/<slug>/<req>
    if "job" in segments:
        segments = segments[: segments.index("job")]
    if not segments:
        return None
    # Workday URLs are host/[locale/]SITE/..., so the site is the FIRST segment.
    # Taking the last one turns ".../targetcareers/login" into site "login".
    site = segments[0]
    if site.lower() in NOT_A_SITE:
        return None

    # Facets carried on the URL, as either readable labels or Workday ids.
    facets: dict[str, list[str]] = {}
    search_text = ""
    for name, value in get_query(url).items():
        if not value:
            continue
        if name.lower() in SEARCH_PARAMS:
            search_text = value
            continue
        facet = FACET_ALIASES.get(name.lower(), name)
        facets.setdefault(facet, []).extend(v for v in value.split(",") if v)

    return {
        "host": parts.netloc,
        "tenant": tenant,
        "site": site,
        "filters": facets,
        "searchText": search_text,
    }


class WorkdayAdapter(Adapter):
    name = "workday"
    description = "Workday CXS API, POST-paginated 20 rows at a time"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parsed = _parse(url)
        if parsed:
            return Match(cls.name, parsed)
        if markup:
            hit = EMBED.search(markup)
            if hit:
                # A link found in a page is usually the board's *login* URL, so
                # its query string is sign-in state ("?redirect=/userHome"), not
                # facets. Keep the path, drop the query.
                path = hit.group(2).split("?", 1)[0]
                parsed = _parse(f"https://{hit.group(1)}/{path}")
                if parsed:
                    return Match(cls.name, parsed, confidence=0.9)
        return None

    def _cxs(self) -> str:
        p = self.params
        return f"https://{p['host']}/wday/cxs/{p['tenant']}/{p['site']}"

    def _post(self, applied: dict[str, list[str]], limit: int, offset: int) -> dict[str, Any]:
        return self.fetcher.post_json(
            f"{self._cxs()}/jobs",
            {
                "appliedFacets": applied,
                "limit": limit,
                "offset": offset,
                "searchText": self.params.get("searchText") or "",
            },
            allow_robots_override=True,
        )

    def _resolve_facets(self) -> dict[str, list[str]]:
        """Turn readable facet values into the ids Workday expects.

        The board publishes its own vocabulary, so one cheap call maps
        "India" -> "c4f78be1a8f1...". Values that already look like ids are
        passed straight through.
        """
        wanted = self.params.get("filters") or {}
        if not wanted:
            return {}

        vocabulary: dict[str, dict[str, str]] = {}
        available: dict[str, list[str]] = {}
        for facet in (self._post({}, 1, 0).get("facets") or []):
            parameter = facet.get("facetParameter")
            if not parameter:
                continue
            vocabulary[parameter] = {
                clean_text(v.get("descriptor")).lower(): v.get("id")
                for v in (facet.get("values") or [])
                if v.get("id")
            }
            available[parameter] = [
                clean_text(v.get("descriptor")) for v in (facet.get("values") or [])
            ]

        applied: dict[str, list[str]] = {}
        for parameter, values in wanted.items():
            known = vocabulary.get(parameter, {})
            resolved = []
            for value in values:
                if value in known.values():
                    resolved.append(value)  # already an id
                elif clean_text(value).lower() in known:
                    resolved.append(known[clean_text(value).lower()])
                else:
                    log.warning(
                        "%s=%r is not a value this board offers - it will NOT filter. "
                        "Available: %s",
                        parameter, value, ", ".join(available.get(parameter, [])[:12]) or "none",
                    )
            if resolved:
                applied[parameter] = resolved
        return applied

    def _detail(self, external_path: str) -> dict[str, Any]:
        try:
            return self.fetcher.get_json(
                f"{self._cxs()}{external_path}", allow_robots_override=True
            ).get("jobPostingInfo", {})
        except Exception:
            return {}

    def fetch_jobs(self) -> Iterator[Job]:
        base_site = f"https://{self.params['host']}/{self.params['site']}"
        offset, total, emitted = 0, None, 0
        applied = self._resolve_facets()
        if applied:
            log.info("applying board facets: %s", applied)

        for _ in range(self.options.max_pages):
            payload = self._post(applied, PAGE_LIMIT, offset)
            postings = payload.get("jobPostings") or []
            total = payload.get("total", total)
            if not postings:
                return

            for item in postings:
                external_path = clean_text(item.get("externalPath"))
                requisition_id = clean_text((item.get("bulletFields") or [""])[0])
                if self.is_known(requisition_id):
                    continue
                url = base_site.rstrip("/") + external_path if external_path else ""
                info = (
                    self._detail(external_path)
                    if (self.options.fetch_details and external_path)
                    else {}
                )
                body = info.get("jobDescription") or ""
                location = clean_text(info.get("location") or item.get("locationsText"))
                extra = info.get("additionalLocations") or []
                if extra:
                    location = " | ".join(
                        dict.fromkeys([location, *(clean_text(x) for x in extra)])
                    ).strip(" |")

                yield self.finalize(
                    Job(
                        title=clean_text(item.get("title")),
                        url=clean_text(info.get("externalUrl")) or url,
                        job_id=clean_text(
                            info.get("jobReqId") or (item.get("bulletFields") or [""])[0]
                        ),
                        location=location,
                        employment_type=clean_text(info.get("timeType")),
                        posted_at=clean_text(
                            info.get("startDate") or info.get("postedOn") or item.get("postedOn")
                        ),
                        description_html=body,
                        description_text=html_to_text(body),
                        apply_url=clean_text(info.get("externalUrl")) or url,
                    )
                )
                emitted += 1
                if self.options.max_jobs and emitted >= self.options.max_jobs:
                    return

            offset += PAGE_LIMIT
            if total is not None and offset >= total:
                return

        # Falling out of the page loop means we hit `max_pages`, not the end
        # of the board - the caller must not treat this pass as complete.
        self.options.truncated = True
