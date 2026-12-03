"""Orchestration: registry -> adapter -> enrich -> store."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from . import db
from .adapters import BY_NAME, Options, detect
from .adapters.generic import GenericAdapter
from .extract import job_from_html
from .http import Fetcher, RobotsDisallowed
from .models import Job

log = logging.getLogger(__name__)

# On these hosts the company is the first path segment, not the subdomain.
_ORG_IN_PATH = ("lever.co", "ashbyhq.com", "greenhouse.io", "smartrecruiters.com", "workable.com")


#: Hosts that belong to an ATS vendor, not to the employer. A careers URL on
#: one of these says nothing about the company's own website.
_ATS_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com",
    "oraclecloud.com", "smartrecruiters.com", "workable.com", "recruitee.com",
    "bamboohr.com", "icims.com", "taleo.net", "successfactors.com",
    "jobvite.com", "personio.de", "teamtailor.com",
)


def derive_website(url: str) -> str:
    """The company's own site, when the careers URL is on it.

    `cohesity.com/careers/...` -> `https://www.cohesity.com`, but a board hosted
    at `jpmc.fa.oraclecloud.com` tells us nothing, so it returns "" rather than
    recording the ATS vendor as the employer's website.
    """
    parts = urlparse(url)
    host = parts.netloc.lower()
    if not host or any(host.endswith(ats) or f".{ats}" in host for ats in _ATS_HOSTS):
        return ""
    return f"{parts.scheme or 'https'}://{parts.netloc}"


def derive_name(url: str) -> str:
    """Best-effort company name from a careers URL, used when none is given."""
    parts = urlparse(url)
    host = parts.netloc.lower().removeprefix("www.")
    segments = [s for s in parts.path.split("/") if s]

    if any(host.endswith(suffix) for suffix in _ORG_IN_PATH) and segments:
        token = segments[0]
    else:
        token = host.split(".")[0]

    return token.replace("-", " ").replace("_", " ").title() or url


@dataclass
class CompanyConfig:
    """One registered board, as `scrape` reads it back out of the database."""

    url: str
    name: str = ""
    adapter: str = ""  # force a specific adapter, else auto-detect
    max_pages: int = 50
    render: bool = False  # use the headless browser for this board
    company_id: int | None = None
    source_id: int | None = None

    def __post_init__(self) -> None:
        if not self.name:
            self.name = derive_name(self.url)


@dataclass
class ScrapeResult:
    company: str
    url: str
    adapter: str = ""
    jobs: list[Job] = field(default_factory=list)
    skipped_known: int = 0
    new_in_db: int = 0
    expired: int = 0
    closed: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def seen(self) -> int:
        return len(self.jobs)


def _describe(job: Job) -> str:
    """One-line summary for the progress log."""
    bits = [job.city or job.location or "-"]
    years = job.max_experience_years
    bits.append(f"{years:g}y" if years is not None else "exp ?")
    if job.seniority:
        bits.append(job.seniority)
    return " · ".join(bits)


def _resolve_adapter(config: CompanyConfig, fetcher: Fetcher):
    if config.adapter:
        adapter_cls = BY_NAME.get(config.adapter)
        if adapter_cls is None:
            raise ValueError(
                f"unknown adapter {config.adapter!r}; available: {', '.join(sorted(BY_NAME))}"
            )
        match = adapter_cls.match(config.url) or adapter_cls.match(
            config.url, fetcher.get_text(config.url)
        )
        params = match.params if match else {}
        if adapter_cls is not GenericAdapter and not params:
            raise ValueError(
                f"{config.adapter} adapter forced, but no board token could be "
                f"derived from {config.url}"
            )
        return adapter_cls, params

    adapter_cls, match, _ = detect(config.url, fetcher)
    return adapter_cls, match.params


def scrape_company(
    config: CompanyConfig,
    fetcher: Fetcher,
    renderer: Any = None,
    connection: Any = None,
) -> ScrapeResult:
    """Scrape every job on one board. Never raises - failures land in
    `result.error`."""
    result = ScrapeResult(company=config.name, url=config.url)

    try:
        adapter_cls, params = _resolve_adapter(config, fetcher)
        result.adapter = adapter_cls.name

        company_id, source_id = config.company_id, config.source_id
        run_id = None
        known: set[str] = set()
        if connection is not None and company_id is not None:
            run_id = db.start_run(connection, company_id, adapter_cls.name, source_id)
            known = db.known_keys(connection, company_id)
            if known:
                log.info("[%s] %d postings already stored", config.name, len(known))

        if adapter_cls is GenericAdapter and renderer is not None:
            params = {**params, "renderer": renderer}

        options = Options(max_pages=config.max_pages, known_keys=known)
        log.info("[%s] using %s adapter", config.name, adapter_cls.name)

        adapter = adapter_cls(
            fetcher=fetcher,
            company=config.name,
            source_url=config.url,
            params=params,
            options=options,
        )

        seen_keys: set[str] = set()
        for job in adapter.fetch_jobs():
            if not job.is_usable():
                continue

            if "pune" not in job.location.lower():
                log.info("[%s] skipped (not Pune): %s — %s", config.name, job.title, job.location)
                continue

            key = job.key()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            # Adapters that return whole boards in one request never call
            # is_known(), so record the key here too.
            options.seen_keys.add(key)

            # An adapter that does not check `known_keys` itself still must not
            # re-fetch what we already have.
            if key in known:
                result.skipped_known += 1
                continue

            job.enrich()
            result.jobs.append(job)
            log.info(
                "[%s] %4d  %-58s %s",
                config.name, result.seen, job.title[:58], _describe(job),
            )

            if connection is not None and company_id is not None:
                if db.store_job(connection, company_id, job, source_id):
                    result.new_in_db += 1

        # Adapters skip known postings before fetching their details, so the
        # bulk of the skipping happens out of the runner's sight.
        result.skipped_known += options.skipped

        if connection is not None and company_id is not None:
            # Only a complete pass proves a posting is gone rather than unseen.
            if not options.truncated and options.seen_keys:
                result.closed = db.close_missing(connection, company_id, options.seen_keys)
                if result.closed:
                    log.info("[%s] %d postings no longer listed", config.name, result.closed)
            result.expired = db.expire_stale_jobs(connection, company_id)
            if result.expired:
                log.info("[%s] %d postings past their apply-by date", config.name, result.expired)
            db.touch_source(connection, source_id)
            if run_id is not None:
                db.finish_run(
                    connection, run_id,
                    seen=result.seen, stored=len(result.jobs),
                    skipped=result.skipped_known, new_jobs=result.new_in_db,
                    expired=result.expired, closed=result.closed,
                )
            connection.commit()

        log.info(
            "[%s] done - %d scraped, %d already stored",
            config.name, len(result.jobs), result.skipped_known,
        )

    except RobotsDisallowed as exc:
        result.error = f"blocked by robots.txt: {exc}"
        log.warning("[%s] %s", config.name, result.error)
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        log.error("[%s] failed - %s", config.name, result.error)

    return result


def scrape_one_job(
    config: CompanyConfig,
    url: str,
    fetcher: Fetcher,
    renderer: Any = None,
    connection: Any = None,
) -> ScrapeResult:
    """Scrape a single job-detail page and store it under this company.

    Read straight from the page (schema.org JSON-LD first, then the DOM) rather
    than through an adapter, so any job URL works - including one the board's
    listing pages no longer show.
    """
    result = ScrapeResult(company=config.name, url=url, adapter="single")
    try:
        markup = renderer.render(url) if renderer is not None else fetcher.get_text(url)
        job = job_from_html(markup, url)
        job.company = job.company or config.name
        job.source_url = url
        if not job.is_usable():
            result.error = "no job posting found on that page"
            log.error("[%s] %s", config.name, result.error)
            return result

        job.enrich()
        result.jobs.append(job)
        log.info("[%s] %s  %s", config.name, job.title[:58], _describe(job))

        if connection is not None and config.company_id is not None:
            if db.store_job(connection, config.company_id, job, config.source_id):
                result.new_in_db += 1
            connection.commit()

    except RobotsDisallowed as exc:
        result.error = f"blocked by robots.txt: {exc}"
        log.warning("[%s] %s", config.name, result.error)
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        log.error("[%s] failed - %s", config.name, result.error)

    return result
