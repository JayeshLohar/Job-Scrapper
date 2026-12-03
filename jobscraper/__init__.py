"""jobscraper - collect job postings from company career pages."""

from . import db
from .http import Fetcher
from .models import Job
from .runner import CompanyConfig, ScrapeResult, scrape_company, scrape_one_job

__version__ = "3.0.0"

__all__ = [
    "CompanyConfig",
    "Fetcher",
    "Job",
    "ScrapeResult",
    "db",
    "scrape_company",
    "scrape_one_job",
]
