"""Database access. MySQL only.

Writes deliberately avoid `ON DUPLICATE KEY UPDATE`: we look the row up, then
INSERT or UPDATE. At a few hundred rows per run the extra SELECT is free, and we
need to know whether a row was new anyway - which the upsert does not report
reliably.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Connection,
    and_,
    create_engine,
    delete,
    func,
    insert,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateColumn

from . import policy
from .models import Job
from .schema import (
    FULLTEXT_INDEX,
    VIEWS,
    companies,
    job_descriptions,
    job_locations,
    jobs,
    locations,
    metadata,
    scrape_runs,
    sources,
)

log = logging.getLogger(__name__)

ENV_VAR = "JOBSCRAPER_DB_URL"
EXAMPLE_URL = "mysql+pymysql://user:password@127.0.0.1:3306/jobscraper?charset=utf8mb4"

class NotConfigured(RuntimeError):
    """No usable database URL was given."""


# --------------------------------------------------------------- connection


def resolve_url(explicit: str | None = None) -> str:
    """Where to store data: the environment, then .env."""
    if explicit:
        return explicit
    if os.environ.get(ENV_VAR):
        return os.environ[ENV_VAR]
    _load_dotenv()
    url = os.environ.get(ENV_VAR)
    if not url:
        raise NotConfigured(
            f"No database configured. Put {ENV_VAR} in .env:\n    {ENV_VAR}={EXAMPLE_URL}"
        )
    return url


def _load_dotenv(path: str | Path = ".env") -> None:
    """Read KEY=VALUE lines from .env without requiring python-dotenv."""
    file = Path(path)
    if not file.exists():
        return
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def safe_url(url: str) -> str:
    """The URL with any password removed, for logs and error messages."""
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", url)


#: MySQL error numbers worth translating into an instruction rather than a stack
#: trace: the account can reach the database but is not allowed to do the work.
_DENIED = (1142, 1044, 1045, 1370)


def explain_database_error(exc: Exception) -> str:
    """A one-paragraph explanation of a MySQL failure, and what to do about it.

    Permission problems are by far the most common way this tool fails on a
    fresh machine, and a SQLAlchemy traceback buries the one line that matters.
    """
    code = getattr(getattr(exc, "orig", None), "args", [None])[0]
    detail = str(getattr(exc, "orig", exc)).strip()
    if code not in _DENIED:
        return f"database error: {detail}"

    url = safe_url(resolve_url())
    database = url.rsplit("/", 1)[-1].partition("?")[0]
    return (
        f"The database refused the operation:\n\n    {detail}\n\n"
        f"The account in {ENV_VAR} does not have the privileges this needs on "
        f"{database!r}. Grant them as an administrator:\n\n"
        f"    GRANT ALL PRIVILEGES ON {database}.* TO '<user>'@'127.0.0.1';\n"
        f"    FLUSH PRIVILEGES;\n\n"
        f"Run SHOW GRANTS as that account to see what it currently has."
    )


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


def _as_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def create_engine_for(url: str) -> Engine:
    """One connection is held for a whole run, so pooling buys nothing - and
    NullPool means `connection.close()` really closes, leaving no MySQL
    connections idling."""
    if not url.startswith("mysql"):
        raise NotConfigured(
            f"Only MySQL is supported; got {safe_url(url)!r}.\n    Expected {EXAMPLE_URL}"
        )
    return create_engine(url, poolclass=NullPool)


def missing_columns(engine: Engine) -> list[str]:
    """The `ALTER TABLE ... ADD COLUMN` statements this database still needs."""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    statements = []
    for table in metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        present = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name not in present:
                ddl = CreateColumn(column).compile(dialect=engine.dialect)
                statements.append(f"ALTER TABLE {table.name} ADD COLUMN {ddl};")
    return statements


def _add_missing_columns(engine: Engine) -> None:
    """Bring an existing database up to the current schema.

    `create_all` adds missing *tables* but never missing *columns*, so a schema
    that grows would otherwise fail against a database created earlier. This
    diffs the declared columns against what is really there and ALTERs the gaps
    in. Renames and type changes still need a rebuild - or Alembic.

    An account without ALTER cannot do any of this, so rather than let the run
    fail later with "Unknown column", the statements it could not apply are
    raised for you to run as an administrator.
    """
    with engine.connect() as connection:
        for statement in missing_columns(engine):
            try:
                connection.execute(text(statement.rstrip(";")))
                connection.commit()
                log.info("migrated: %s", statement)
            except Exception as exc:
                connection.rollback()
                log.debug("could not apply %s: %s", statement, exc)

    remaining = missing_columns(engine)
    if remaining:
        raise NotConfigured(
            "This database is missing columns the scraper needs, and they could "
            "not be added automatically - the configured account most likely has "
            "no ALTER privilege. Run these as an administrator:\n\n    "
            + "\n    ".join(remaining)
        )


def init(engine: Engine) -> None:
    """Create tables, add any newly declared columns, then views and indexes."""
    metadata.create_all(engine)
    _add_missing_columns(engine)
    with engine.connect() as connection:
        for name, body in VIEWS.items():
            # CREATE OR REPLACE, so a view whose definition changed is updated
            # rather than left pointing at columns that no longer exist.
            try:
                connection.execute(text(f"CREATE OR REPLACE VIEW {name} AS {body}"))
                connection.commit()
            except Exception as exc:  # a view is a convenience, never a blocker
                connection.rollback()
                log.debug("could not create view %s: %s", name, exc)
        try:
            connection.execute(text(FULLTEXT_INDEX))
            connection.commit()
        except Exception:  # already exists
            connection.rollback()


def connect(url: str | None = None) -> Connection:
    engine = create_engine_for(resolve_url(url))
    init(engine)
    return engine.connect()


# ---------------------------------------------------------- company registry


def _matches(short_name: str, name: str = ""):
    """Both columns are unique, so a row under either one is the same company."""
    return (companies.c.short_name == short_name) | (companies.c.name == (name or short_name))


def _identifies(token: str):
    """What `--company` accepts: the id, the short form, or the full name.

    A digits-only token is still checked against `short_name` too, so a company
    short-formed `2024` is reachable rather than shadowed by row 2024.
    """
    clause = _matches(token)
    if str(token).isdigit():
        clause = (companies.c.id == int(token)) | clause
    return clause


def add_company(
    connection: Connection,
    name: str,
    short_name: str,
    careers_url: str,
    adapter: str = "",
    filters: dict[str, Any] | None = None,
    render: bool = False,
    max_pages: int = 50,
    website: str = "",
) -> tuple[int, int]:
    """Register a company and its careers board. Returns (company_id, source_id).

    Re-adding the same company updates the board in place rather than creating
    a second one, so fixing a wrong URL is just `add` again.
    """
    timestamp = now()
    row = connection.execute(
        select(companies.c.id, companies.c.website).where(_matches(short_name, name))
    ).first()

    if row is None:
        company_id = int(
            connection.execute(
                insert(companies).values(
                    name=name,
                    short_name=short_name,
                    website=website or None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            ).inserted_primary_key[0]
        )
    else:
        company_id = int(row.id)
        changes: dict[str, Any] = {
            "name": name,
            "short_name": short_name,
            "updated_at": timestamp,
        }
        # Only fill the website in; never blank one that is already known.
        if website and not row.website:
            changes["website"] = website
        connection.execute(update(companies).where(companies.c.id == company_id).values(**changes))

    encoded = json.dumps(filters, sort_keys=True)[:2000] if filters else None
    board = {
        "url": careers_url,
        "url_hash": _hash(careers_url),
        "adapter": adapter or None,
        "filters": encoded,
        "render": bool(render),
        "max_pages": max_pages,
    }

    # One board per company: `add` replaces it, so a corrected URL never leaves
    # the wrong one behind still being scraped.
    existing = connection.execute(
        select(sources.c.id).where(sources.c.company_id == company_id).order_by(sources.c.id)
    ).scalars().all()
    if existing:
        source_id = int(existing[0])
        connection.execute(update(sources).where(sources.c.id == source_id).values(**board))
        for extra in existing[1:]:
            connection.execute(delete(sources).where(sources.c.id == extra))
    else:
        source_id = int(
            connection.execute(
                insert(sources).values(company_id=company_id, created_at=timestamp, **board)
            ).inserted_primary_key[0]
        )
    return company_id, source_id


def find_company(connection: Connection, token: str) -> dict[str, Any] | None:
    """Look a company up by id, short form or full name, with its board."""
    row = connection.execute(
        select(companies.c.id, companies.c.name, companies.c.short_name)
        .where(_identifies(token))
        .order_by(companies.c.id)
    ).first()
    if row is None:
        return None
    board = connection.execute(
        select(
            sources.c.id.label("source_id"),
            sources.c.url,
            sources.c.adapter,
            sources.c.render,
            sources.c.max_pages,
        )
        .where(sources.c.company_id == row.id)
        .order_by(sources.c.id)
        .limit(1)
    ).first()
    return {
        "id": int(row.id),
        "name": row.name,
        "short_name": row.short_name,
        **(dict(board._mapping) if board else {}),
    }


def remove_company(connection: Connection, company_id: int) -> int:
    """Delete a company. Cascades to its source, jobs and descriptions."""
    result = connection.execute(companies.delete().where(companies.c.id == company_id))
    return int(result.rowcount or 0)


def touch_source(connection: Connection, source_id: int | None) -> None:
    if source_id is not None:
        connection.execute(
            update(sources).where(sources.c.id == source_id).values(last_scraped_at=now())
        )


# ------------------------------------------------------------------ places


def location_id(connection: Connection, city: str, region: str, country: str) -> int | None:
    """Find or create a place. Deduplicated across every job and company."""
    city, region, country = (city or "").strip(), (region or "").strip(), (country or "").strip()
    if not any((city, region, country)):
        return None
    row = connection.execute(
        select(locations.c.id).where(
            and_(
                locations.c.city == city,
                locations.c.region == region,
                locations.c.country == country,
            )
        )
    ).first()
    if row is not None:
        return int(row.id)
    return int(
        connection.execute(
            insert(locations).values(city=city, region=region, country=country, created_at=now())
        ).inserted_primary_key[0]
    )


# ------------------------------------------------------------------- jobs


def known_keys(connection: Connection, company_id: int) -> set[str]:
    """Postings already stored, whatever their status."""
    return set(
        connection.execute(
            select(jobs.c.external_id).where(jobs.c.company_id == company_id)
        ).scalars()
    )


def store_job(
    connection: Connection,
    company_id: int,
    job: Job,
    source_id: int | None = None,
) -> bool:
    """Store a posting, its description and its locations. True if it was new.

    The filter's verdict is stored alongside rather than deciding whether to
    store at all, so a rejected posting can be inspected and the rules retuned.
    """
    places = job.places()
    primary = places[0][0] if places else None
    external_id = job.key()[:190]
    reason = policy.judge(job.title, job.max_experience_years)

    values: dict[str, Any] = {
        "company_id": company_id,
        "source_id": source_id,
        "external_id": external_id,
        "title": job.title[:300],
        "seniority": job.seniority or None,
        "max_experience_years": job.max_experience_years,
        "department": job.department[:190] or None,
        "employment_type": job.employment_type[:60] or None,
        "primary_location_id": (
            location_id(connection, primary.city, primary.region, primary.country)
            if primary
            else None
        ),
        "posted_date": _as_date(job.posted_date),
        "apply_by_date": _as_date(job.apply_by_date),
        "url": job.url[:1000],
        "content_hash": job.content_hash(),
        "lifecycle_status": "open",
        "is_rejected": bool(reason),
        "rejection_reason": reason[:200] or None,
        "scraped_at": now(),
    }

    existing = connection.execute(
        select(jobs.c.id).where(
            and_(jobs.c.company_id == company_id, jobs.c.external_id == external_id)
        )
    ).first()

    if existing is None:
        job_id = int(connection.execute(insert(jobs).values(**values)).inserted_primary_key[0])
        new = True
    else:
        job_id = int(existing.id)
        connection.execute(update(jobs).where(jobs.c.id == job_id).values(**values))
        new = False

    _store_description(connection, job_id, job.description_text)
    _store_locations(connection, job_id, places)
    return new


def _store_description(connection: Connection, job_id: int, description: str) -> None:
    connection.execute(delete(job_descriptions).where(job_descriptions.c.job_id == job_id))
    if description:
        connection.execute(insert(job_descriptions).values(job_id=job_id, description=description))


def _store_locations(connection: Connection, job_id: int, places) -> None:
    connection.execute(delete(job_locations).where(job_locations.c.job_id == job_id))
    rows, seen = [], set()
    for index, (place, _raw) in enumerate(places):
        place_id = location_id(connection, place.city, place.region, place.country)
        if place_id is None or place_id in seen:
            continue
        seen.add(place_id)
        rows.append({"job_id": job_id, "location_id": place_id, "is_primary": index == 0})
    if rows:
        connection.execute(insert(job_locations), rows)


# -------------------------------------------------------------- lifecycle


def expire_stale_jobs(
    connection: Connection, company_id: int | None = None, today: date | None = None
) -> int:
    """Mark postings whose apply-by date has passed as ``expired``."""
    today = today or date.today()
    conditions = [
        jobs.c.lifecycle_status == "open",
        jobs.c.apply_by_date.is_not(None),
        jobs.c.apply_by_date < today,
    ]
    if company_id is not None:
        conditions.append(jobs.c.company_id == company_id)

    stale = connection.execute(select(jobs.c.id).where(and_(*conditions))).scalars().all()
    if not stale:
        return 0
    connection.execute(update(jobs).where(jobs.c.id.in_(stale)).values(lifecycle_status="expired"))
    return len(stale)


def close_missing(connection: Connection, company_id: int, seen_keys: set[str]) -> int:
    """Mark postings the board no longer lists as ``closed``.

    Only safe after a *complete* pass over a board - the caller decides that.
    """
    rows = connection.execute(
        select(jobs.c.id, jobs.c.external_id).where(
            and_(jobs.c.company_id == company_id, jobs.c.lifecycle_status != "closed")
        )
    ).all()
    gone = [int(r.id) for r in rows if r.external_id not in seen_keys]
    if not gone:
        return 0
    connection.execute(update(jobs).where(jobs.c.id.in_(gone)).values(lifecycle_status="closed"))
    return len(gone)


# ------------------------------------------------------------------- runs


def start_run(
    connection: Connection, company_id: int, adapter: str, source_id: int | None = None
) -> int:
    return int(
        connection.execute(
            insert(scrape_runs).values(
                company_id=company_id, source_id=source_id, adapter=adapter, started_at=now()
            )
        ).inserted_primary_key[0]
    )


def finish_run(connection: Connection, run_id: int, **counts: Any) -> None:
    connection.execute(
        update(scrape_runs)
        .where(scrape_runs.c.id == run_id)
        .values(
            finished_at=now(),
            seen=counts.get("seen", 0),
            stored=counts.get("stored", 0),
            skipped=counts.get("skipped", 0),
            new_jobs=counts.get("new_jobs", 0),
            expired=counts.get("expired", 0),
            closed=counts.get("closed", 0),
            error=(counts.get("error") or None),
        )
    )


# ---------------------------------------------------------------- readers


def counts(connection: Connection, company_id: int) -> dict[str, int]:
    """How many postings are stored for a company, by lifecycle."""

    def tally(*conditions) -> int:
        return int(
            connection.execute(
                select(func.count())
                .select_from(jobs)
                .where(and_(jobs.c.company_id == company_id, *conditions))
            ).scalar_one()
        )

    return {
        "stored": tally(),
        "open": tally(jobs.c.lifecycle_status == "open", jobs.c.is_rejected.is_(False)),
        "expired": tally(jobs.c.lifecycle_status.in_(("expired", "closed"))),
    }
