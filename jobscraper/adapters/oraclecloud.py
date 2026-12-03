"""Oracle Recruiting Cloud - "Candidate Experience" sites.

URLs look like::

    https://<tenant>.fa.<dc>.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/jobs?...

The page itself is an empty SPA shell, but it is backed by a public REST API:

    /hcmRestApi/resources/latest/recruitingCEJobRequisitions      (search + list)
    /hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails (one posting)

Both take Oracle's ``finder`` syntax: ``findReqs;name=value,name=value``.
Filters the user already picked in the browser (location, category facets,
keyword) are carried over from the careers URL's query string, so scraping a
filtered board returns exactly the filtered set.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterator
from urllib.parse import quote, urlparse

from ..models import Job
from ..utils import clean_text, get_query, html_to_text
from .base import Adapter, Match

log = logging.getLogger(__name__)

API = "/hcmRestApi/resources/latest"
PAGE_LIMIT = 200  # the API silently caps `limit` here

# Finder parameters the API accepts, keyed by lowercase name so we can map them
# from the careers-page query string whatever its casing. Everything else in the
# URL (`mode`, `locationLevel`, ...) is UI-only state and makes the API 400.
FINDER_PARAMS = {
    p.lower(): p
    for p in (
        "keyword",
        "location",
        "locationId",
        "radius",
        "radiusUnit",
        "selectedCategoriesFacet",
        "selectedLocationsFacet",
        "selectedTitlesFacet",
        "selectedOrganizationsFacet",
        "selectedWorkplaceTypesFacet",
        "selectedPostingDatesFacet",
        "selectedWorkLocationsFacet",
        "selectedFlexFieldsFacets",
        "lastSelectedFacet",
        "jobFamilyId",
        "organizationId",
        "workplaceType",
        "hotJobFlag",
    )
}

#: Parameters that are genuinely UI-only - expected, and safe to drop.
UI_ONLY_PARAMS = {"mode", "locationlevel", "sortby", "page", "tab", "selectedlocation"}

EMBED = re.compile(
    r"https?://([A-Za-z0-9.-]*oraclecloud\.com)/hcmUI/CandidateExperience/"
    r"([A-Za-z-]+)/sites/([A-Za-z0-9_-]+)",
    re.I,
)


def _parse(url: str) -> dict[str, Any] | None:
    parts = urlparse(url)
    if "oraclecloud.com" not in parts.netloc.lower():
        return None
    segments = [s for s in parts.path.split("/") if s]
    if "CandidateExperience" not in segments or "sites" not in segments:
        return None

    site_index = segments.index("sites")
    if site_index + 1 >= len(segments):
        return None
    lang_index = site_index - 1
    lang = segments[lang_index] if lang_index > segments.index("CandidateExperience") else "en"

    filters = {}
    for name, value in get_query(url).items():
        canonical = FINDER_PARAMS.get(name.lower())
        if canonical and value:
            filters[canonical] = value
        elif not value:
            continue
        elif name.lower() in UI_ONLY_PARAMS:
            log.debug("ignoring UI-only parameter %s=%s", name, value)
        else:
            # Nearly always a mangled URL - a filter the user meant to apply
            # that will not be applied. Silence here means scraping the whole
            # board by accident, so say so.
            log.warning(
                "parameter %r is not a board filter and will NOT narrow the "
                "results - check the URL is quoted correctly",
                name,
            )

    if get_query(url) and not filters:
        log.warning(
            "no filters were recognised in this URL - the whole board will be scraped"
        )

    return {
        "host": parts.netloc,
        "lang": lang,
        "site": segments[site_index + 1],
        "filters": filters,
    }


class OracleCloudAdapter(Adapter):
    name = "oraclecloud"
    description = "Oracle Recruiting Cloud REST API, offset-paginated, keeps URL filters"

    @classmethod
    def match(cls, url: str, markup: str | None = None) -> Match | None:
        parsed = _parse(url)
        if parsed:
            return Match(cls.name, parsed)
        if markup:
            hit = EMBED.search(markup)
            if hit:
                parsed = _parse(
                    f"https://{hit.group(1)}/hcmUI/CandidateExperience/"
                    f"{hit.group(2)}/sites/{hit.group(3)}/jobs"
                )
                if parsed:
                    return Match(cls.name, parsed, confidence=0.9)
        return None

    # ------------------------------------------------------------------ API

    def _finder(self, **params: Any) -> str:
        """Build ``findReqs;a=1,b=2`` with values percent-encoded.

        Values matter here: facet selections are semicolon-joined lists, and a
        raw ``;`` would terminate the finder name.
        """
        pairs = [f"{k}={quote(str(v), safe='')}" for k, v in params.items()]
        return "findReqs;" + ",".join(pairs)

    def _search(self, offset: int, limit: int) -> dict[str, Any]:
        finder = self._finder(
            siteNumber=self.params["site"],
            limit=limit,
            offset=offset,
            sortBy="POSTING_DATES_DESC",
            **self.params.get("filters", {}),
        )
        payload = self.fetcher.get_json(
            f"https://{self.params['host']}{API}/recruitingCEJobRequisitions"
            f"?onlyData=true&expand=requisitionList&finder={finder}",
            allow_robots_override=True,
        )
        items = payload.get("items") or [{}]
        return items[0]

    def _detail(self, requisition_id: str) -> dict[str, Any]:
        try:
            payload = self.fetcher.get_json(
                f"https://{self.params['host']}{API}/recruitingCEJobRequisitionDetails"
                f"?onlyData=true&expand=all"
                f"&finder=ById;Id={quote(requisition_id, safe='')}"
                f",siteNumber={self.params['site']}",
                allow_robots_override=True,
            )
        except Exception as exc:
            log.debug("detail lookup failed for %s: %s", requisition_id, exc)
            return {}
        items = payload.get("items") or []
        return items[0] if items else {}

    # ------------------------------------------------------------- crawling

    def _job_url(self, requisition_id: str) -> str:
        p = self.params
        return (
            f"https://{p['host']}/hcmUI/CandidateExperience/{p['lang']}"
            f"/sites/{p['site']}/job/{requisition_id}"
        )

    def _build(self, listing: dict[str, Any], detail: dict[str, Any]) -> Job:
        requisition_id = clean_text(listing.get("Id") or detail.get("Id"))
        body = "".join(
            str(detail.get(key) or "")
            for key in (
                "ExternalDescriptionStr",
                "ExternalResponsibilitiesStr",
                "ExternalQualificationsStr",
            )
        )
        location = clean_text(listing.get("PrimaryLocation") or detail.get("PrimaryLocation"))
        url = self._job_url(requisition_id)

        return Job(
            title=clean_text(listing.get("Title") or detail.get("Title")),
            url=url,
            job_id=requisition_id,
            location=location,
            apply_by=clean_text(
                detail.get("ExternalPostedEndDate") or listing.get("PostingEndDate")
            ),
            department=clean_text(
                listing.get("JobFamily")
                or detail.get("Category")
                or listing.get("JobFunction")
                or detail.get("Organization")
            ),
            employment_type=clean_text(
                detail.get("JobSchedule")
                or listing.get("JobSchedule")
                or detail.get("ContractType")
                or detail.get("RequisitionType")
            ),
            posted_at=clean_text(
                listing.get("PostedDate") or detail.get("ExternalPostedStartDate")
            ),
            description_html=body,
            description_text=html_to_text(body) or clean_text(listing.get("ShortDescriptionStr")),
            apply_url=url,
        )

    def fetch_jobs(self) -> Iterator[Job]:
        limit = min(self.options.page_size or PAGE_LIMIT, PAGE_LIMIT)
        offset, emitted, total = 0, 0, None
        consecutive_known = 0

        for _ in range(self.options.max_pages):
            result = self._search(offset, limit)
            postings = result.get("requisitionList") or []
            if total is None:
                total = result.get("TotalJobsCount")
                log.info("%s postings match this search", total)
            if not postings:
                return

            for listing in postings:
                requisition_id = clean_text(listing.get("Id"))
                # Results come back newest-first, so once we are into postings we
                # already have, skip them without paying for a detail request.
                if self.is_known(requisition_id):
                    consecutive_known += 1
                    log.debug("already stored, skipping %s", requisition_id)
                    if self.should_stop_after(consecutive_known):
                        log.info(
                            "reached %d consecutive known postings - stopping early",
                            consecutive_known,
                        )
                        return
                    continue
                consecutive_known = 0

                detail = (
                    self._detail(requisition_id)
                    if self.options.fetch_details and requisition_id
                    else {}
                )
                yield self.finalize(self._build(listing, detail))
                emitted += 1
                if self.options.max_jobs and emitted >= self.options.max_jobs:
                    return

            offset += limit
            if total is not None and offset >= total:
                return

        # Falling out of the page loop means we hit `max_pages`, not the end
        # of the board - the caller must not treat this pass as complete.
        self.options.truncated = True
