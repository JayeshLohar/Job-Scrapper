"""Database schema (MySQL).

Only scraped data is stored:

    companies ──► sources            what to scrape, registered by `add`
        │
        └──► jobs                    the posting itself
             job_descriptions        the long text, off the hot table
             job_locations ──► locations
             scrape_runs             one row per run, for the log
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    UniqueConstraint,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.mysql import MEDIUMTEXT

metadata = MetaData()

LIFECYCLE_STATUSES = ("open", "expired", "closed")


def _pk() -> Column:
    return Column("id", BigInteger, primary_key=True, autoincrement=True)


companies = Table(
    "companies",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", String(120), nullable=False, unique=True),
    #: the handle you type on the command line, e.g. `jpmc`
    Column("short_name", String(40), nullable=False, unique=True),
    Column("website", String(255)),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

sources = Table(
    "sources",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("company_id", Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
    Column("url", String(1000), nullable=False),
    # A 1000-char URL cannot be indexed on MySQL, so uniqueness runs on a hash.
    Column("url_hash", String(40), nullable=False),
    Column("adapter", String(40)),
    # The board filters this source is scoped to, as JSON.
    Column("filters", String(2000)),
    # How this board needs to be crawled - decided once, when the company is added.
    Column("render", Boolean, nullable=False, default=False, server_default=sql_text("0")),
    Column("max_pages", Integer, nullable=False, default=50, server_default=sql_text("50")),
    Column("last_scraped_at", DateTime),
    Column("created_at", DateTime),
    UniqueConstraint("company_id", "url_hash", name="uq_source_company_url"),
)

#: Deduplicated places, referenced by every posting in them.
locations = Table(
    "locations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("city", String(120), nullable=False, default="", server_default=""),
    Column("region", String(120), nullable=False, default="", server_default=""),
    Column("country", String(120), nullable=False, default="", server_default=""),
    Column("created_at", DateTime),
    UniqueConstraint("city", "region", "country", name="uq_location"),
    Index("ix_locations_city", "city"),
)

#: The posting, as the board published it.
jobs = Table(
    "jobs",
    metadata,
    _pk(),
    Column("company_id", Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
    Column("source_id", Integer, ForeignKey("sources.id", ondelete="SET NULL")),
    # The board's requisition id, and the dedupe key. Sites crawled generically
    # have no id, so a hash of the URL stands in.
    Column("external_id", String(190), nullable=False),
    Column("title", String(300), nullable=False),
    Column("seniority", String(20)),
    #: Years of experience the posting asks for: the top of a stated range
    #: ("3-5 years" -> 5), or the figure itself when it is open-ended ("5+" -> 5).
    Column("max_experience_years", Numeric(4, 1)),
    Column("department", String(190)),
    Column("employment_type", String(60)),
    Column("primary_location_id", Integer, ForeignKey("locations.id", ondelete="SET NULL")),
    Column("posted_date", Date),
    Column("apply_by_date", Date),
    Column("url", String(1000)),
    # Identical roles reposted under a fresh id share this.
    Column("content_hash", String(40)),
    Column(
        "lifecycle_status",
        Enum(*LIFECYCLE_STATUSES, name="lifecycle_status"),
        nullable=False,
        default="open",
        server_default="open",
    ),
    #: The filter's verdict. Rejected postings are kept, not dropped, so you can
    #: see what was screened out and retune `policy.py` without re-scraping.
    Column("is_rejected", Boolean, nullable=False, default=False, server_default=sql_text("0")),
    Column("rejection_reason", String(200)),
    Column("scraped_at", DateTime),
    UniqueConstraint("company_id", "external_id", name="uq_job_company_external_id"),
    Index("ix_jobs_company", "company_id"),
    Index("ix_jobs_lifecycle", "lifecycle_status"),
    Index("ix_jobs_posted_date", "posted_date"),
    Index("ix_jobs_apply_by_date", "apply_by_date"),
    Index("ix_jobs_location", "primary_location_id"),
    Index("ix_jobs_content_hash", "content_hash"),
    Index("ix_jobs_experience", "max_experience_years"),
    Index("ix_jobs_rejected", "is_rejected"),
)

#: Kept apart so `jobs` scans stay small - descriptions can be tens of kilobytes.
job_descriptions = Table(
    "job_descriptions",
    metadata,
    Column("job_id", BigInteger, ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True),
    Column("description", MEDIUMTEXT, nullable=False)
)

job_locations = Table(
    "job_locations",
    metadata,
    # A surrogate key as well as the pair, because database tools order by `id`.
    _pk(),
    Column("job_id", BigInteger, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
    Column("location_id", Integer, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False),
    Column("is_primary", Boolean, nullable=False, default=False, server_default=sql_text("0")),
    UniqueConstraint("job_id", "location_id", name="uq_job_location"),
    Index("ix_job_locations_location", "location_id"),
)

scrape_runs = Table(
    "scrape_runs",
    metadata,
    _pk(),
    Column("company_id", Integer, ForeignKey("companies.id", ondelete="CASCADE")),
    Column("source_id", Integer, ForeignKey("sources.id", ondelete="SET NULL")),
    Column("adapter", String(40)),
    Column("started_at", DateTime),
    Column("finished_at", DateTime),
    Column("seen", Integer, default=0),
    Column("stored", Integer, default=0),
    Column("skipped", Integer, default=0),
    Column("new_jobs", Integer, default=0),
    Column("expired", Integer, default=0),
    Column("closed", Integer, default=0),
    Column("error", String(500)),
)

# ---------------------------------------------------------------------- views
#
# MySQL has no materialised views, so these are ordinary views over indexed base
# tables: no refresh step, never stale. They put the split tables back together
# for reading, which is exactly what splitting them costs you.

_JOB_COLUMNS = """
    j.id, c.name AS company, c.short_name, j.external_id, j.title, j.seniority,
    j.max_experience_years, j.department, j.employment_type,
    l.city, l.region, l.country,
    j.lifecycle_status, j.posted_date, j.apply_by_date, j.url, j.scraped_at
"""
_JOB_JOINS = """
    FROM jobs j
    JOIN companies c ON c.id = j.company_id
    LEFT JOIN locations l ON l.id = j.primary_location_id
"""

VIEWS = {
    # Passed the filter and still listed - the day-to-day list.
    "open_jobs": (
        f"SELECT {_JOB_COLUMNS} {_JOB_JOINS} "
        "WHERE j.lifecycle_status = 'open' AND j.is_rejected = 0"
    ),
    # Screened out, with the reason - too senior, or too many years.
    "rejected_jobs": (
        f"SELECT {_JOB_COLUMNS}, j.rejection_reason {_JOB_JOINS} WHERE j.is_rejected = 1"
    ),
    # Deadline passed, or the board stopped listing it.
    "expired_jobs": (
        f"SELECT {_JOB_COLUMNS} {_JOB_JOINS} "
        "WHERE j.lifecycle_status IN ('expired', 'closed')"
    ),
    # Everything joined back together - the view to browse in TablePlus.
    "job_details": f"""
        SELECT {_JOB_COLUMNS}, j.is_rejected, j.rejection_reason,
               (SELECT COUNT(*) FROM job_locations jl WHERE jl.job_id = j.id) AS location_count,
               d.description
        {_JOB_JOINS}
        LEFT JOIN job_descriptions d ON d.job_id = j.id
    """,
}

#: Makes MATCH ... AGAINST work on descriptions.
FULLTEXT_INDEX = "CREATE FULLTEXT INDEX ft_job_descriptions ON job_descriptions (description)"
