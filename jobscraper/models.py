"""Normalised job record shared by every adapter."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .enrich import parse_experience, parse_locations, parse_seniority
from .utils import to_iso_date

#: Same separators `parse_locations` splits on, so raw parts line up with Places.
_LOCATION_PARTS = re.compile(r"\s*[|;]\s*|\s+/\s+")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    company: str = ""
    title: str = ""
    url: str = ""
    job_id: str = ""

    # Location: `location` is whatever the board gave us, the rest is derived.
    location: str = ""
    city: str = ""
    region: str = ""
    country: str = ""

    department: str = ""
    employment_type: str = ""
    seniority: str = ""

    #: Derived from the description: the years of experience it asks for.
    max_experience_years: float | None = None

    salary: str = ""  # as published; not stored in the database
    posted_at: str = ""
    apply_by: str = ""  # last date to apply, when the board publishes one

    description_text: str = ""
    description_html: str = ""
    apply_url: str = ""

    source: str = ""  # adapter that produced the record
    source_url: str = ""  # careers page the crawl started from
    scraped_at: str = field(default_factory=_now)

    # ------------------------------------------------------------- identity

    def fingerprint(self) -> str:
        """Stable id used to de-duplicate across pages and runs."""
        basis = self.url or f"{self.company}|{self.title}|{self.location}|{self.job_id}"
        return hashlib.sha1(basis.strip().lower().encode("utf-8")).hexdigest()[:16]

    def key(self) -> str:
        """The posting's identifier within a company: the ATS requisition id
        where we have one, otherwise a hash so generic-crawled jobs still
        de-duplicate."""
        return self.job_id.strip() or self.fingerprint()

    def content_hash(self) -> str:
        """Identifies the *role*, not the posting.

        Boards frequently repost an identical role under a fresh requisition id;
        a shared hash lets you collapse those without losing either row.
        """
        basis = "|".join(
            (
                self.title.strip().lower(),
                self.city.strip().lower(),
                self.department.strip().lower(),
                self.description_text.strip()[:1000].lower(),
            )
        )
        return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    @property
    def posted_date(self) -> str:
        return to_iso_date(self.posted_at)

    @property
    def apply_by_date(self) -> str:
        return to_iso_date(self.apply_by)

    def is_usable(self) -> bool:
        return bool(self.title and self.url)

    # ----------------------------------------------------------- enrichment

    def places(self) -> list[tuple[Any, str]]:
        """Every office this posting lists, primary first, as (Place, raw)."""
        parts = [p.strip() for p in _LOCATION_PARTS.split(self.location) if p.strip()]
        found = [(place, raw) for place, raw in zip(parse_locations(self.location), parts)]
        # Put a place with an actual city first - that is the "primary" one.
        found.sort(key=lambda item: not item[0].city)
        return found

    def enrich(self) -> "Job":
        """Fill the derived fields. Safe to call more than once."""
        places = parse_locations(self.location)
        if places:
            primary = next((p for p in places if p.city), places[0])
            self.city = self.city or primary.city
            self.region = self.region or primary.region
            self.country = self.country or primary.country

        if not self.seniority:
            self.seniority = parse_seniority(self.title)

        if self.max_experience_years is None:
            self.max_experience_years = parse_experience(
                self.description_text, self.title
            ).years
        return self
