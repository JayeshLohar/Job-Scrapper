"""End-to-end crawl test against a local 3-page careers site.

Proves the generic adapter walks every page of a pager, follows each posting,
extracts details, and stops when the pager runs out - with no external network.
The database-backed cases use the MySQL test database and skip without it.
"""

from __future__ import annotations

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jobscraper.http import Fetcher  # noqa: E402
from jobscraper.runner import CompanyConfig, scrape_company, scrape_one_job  # noqa: E402
from test_db import mysql_test_url  # noqa: E402

MYSQL_URL = mysql_test_url()

PAGES = 3
PER_PAGE = 4
TOTAL = PAGES * PER_PAGE

LISTING = """<html><body>
<h1>Careers</h1>
<ul>{cards}</ul>
<nav class="pagination">{pager}</nav>
<a href="/privacy">Privacy</a>
<a href="/about">About us</a>
</body></html>"""

CARD = """<li class="job-card">
  <a href="/careers/job/{id}">{title}</a>
  <span class="job-location">{location}</span>
  <span class="job-department">{department}</span>
</li>"""

DETAIL = """<html><head>
<script type="application/ld+json">
{{"@context":"https://schema.org","@type":"JobPosting",
  "title":"{title}","datePosted":"2026-06-0{id}",
  "employmentType":"FULL_TIME",
  "hiringOrganization":{{"@type":"Organization","name":"Testco"}},
  "jobLocation":{{"@type":"Place","address":{{"addressLocality":"{location}",
     "addressCountry":"India"}}}},
  "description":"<p>Own the {title} charter. Apply now.</p>"}}
</script></head><body><h1>{title}</h1></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        parts = urlparse(self.path)
        if parts.path.startswith("/careers/job/"):
            job_id = int(parts.path.rsplit("/", 1)[1])
            body = DETAIL.format(
                id=(job_id % 9) + 1,
                title=f"Engineer {job_id}",
                location="Pune" if job_id % 2 else "Mumbai",
            )
        elif parts.path == "/careers":
            page = int(parse_qs(parts.query).get("page", ["1"])[0])
            start = (page - 1) * PER_PAGE
            cards = "".join(
                CARD.format(
                    id=start + i,
                    title=f"Engineer {start + i}",
                    location="Pune" if (start + i) % 2 else "Mumbai",
                    department="Engineering",
                )
                for i in range(PER_PAGE if page <= PAGES else 0)
            )
            pager = (
                f'<a class="next" href="/careers?page={page + 1}">Next &rsaquo;</a>'
                if page < PAGES
                else '<span class="next disabled">Next</span>'
            )
            body = LISTING.format(cards=cards, pager=pager)
        else:
            self.send_error(404)
            return

        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # silence the test server
        pass


class TestPaginatedCrawl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def fresh_database(self):
        """An empty MySQL test database, ready for a run."""
        from jobscraper import db
        from jobscraper.schema import (
            companies, job_descriptions, job_locations, jobs, locations,
            scrape_runs, sources,
        )

        connection = db.connect(MYSQL_URL)
        for table in (
            job_locations, job_descriptions, scrape_runs, jobs, sources,
            locations, companies,
        ):
            connection.execute(table.delete())
        connection.commit()
        return connection

    def scrape(self, **overrides):
        config = CompanyConfig(url=f"{self.base}/careers", name="Testco", **overrides)
        return scrape_company(config, Fetcher(delay=0, respect_robots=False))

    def test_walks_every_page(self):
        result = self.scrape()
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.adapter, "generic")
        self.assertEqual(len(result.jobs), TOTAL)
        self.assertEqual({j.title for j in result.jobs}, {f"Engineer {i}" for i in range(TOTAL)})

    def test_details_are_extracted(self):
        job = next(j for j in self.scrape().jobs if j.title == "Engineer 1")
        self.assertEqual(job.company, "Testco")
        self.assertEqual(job.location, "Pune, India")
        self.assertEqual(job.employment_type, "FULL_TIME")
        self.assertEqual(job.department, "Engineering")  # filled in from the listing row
        self.assertIn("Own the Engineer 1 charter", job.description_text)
        self.assertTrue(job.url.endswith("/careers/job/1"))

    def test_non_job_links_excluded(self):
        urls = {job.url for job in self.scrape().jobs}
        self.assertFalse([u for u in urls if "/privacy" in u or "/about" in u])

    def test_max_pages_caps_the_crawl(self):
        self.assertEqual(len(self.scrape(max_pages=2).jobs), 2 * PER_PAGE)

    def test_no_duplicates_across_pages(self):
        jobs = self.scrape().jobs
        self.assertEqual(len({j.key() for j in jobs}), len(jobs))

    def test_missing_page_is_reported_not_raised(self):
        config = CompanyConfig(url=f"{self.base}/nope", name="Testco")
        result = scrape_company(config, Fetcher(delay=0, respect_robots=False))
        self.assertEqual(result.jobs, [])
        self.assertTrue(result.ok)  # a 404 landing page is an empty crawl, not a crash

    # ------------------------------------------------------ single job scrape

    def test_scraping_one_url_reads_that_page_only(self):
        config = CompanyConfig(url=f"{self.base}/careers", name="Testco")
        result = scrape_one_job(
            config, f"{self.base}/careers/job/1", Fetcher(delay=0, respect_robots=False)
        )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.jobs), 1)
        job = result.jobs[0]
        self.assertEqual(job.title, "Engineer 1")
        self.assertEqual(job.city, "Pune")
        self.assertIn("Own the Engineer 1 charter", job.description_text)

    def test_a_page_with_no_posting_is_an_error_not_a_crash(self):
        config = CompanyConfig(url=f"{self.base}/careers", name="Testco")
        result = scrape_one_job(
            config, f"{self.base}/nope", Fetcher(delay=0, respect_robots=False)
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.jobs, [])

    # ------------------------------------------------------- with a database

    @unittest.skipUnless(MYSQL_URL, "no MySQL reachable")
    def test_second_run_skips_everything_already_stored(self):
        from jobscraper import db

        connection = self.fresh_database()
        try:
            company_id, source_id = db.add_company(
                connection, "Testco", "testco", f"{self.base}/careers", "generic"
            )
            config = CompanyConfig(
                url=f"{self.base}/careers", name="Testco",
                company_id=company_id, source_id=source_id,
            )
            fetcher = Fetcher(delay=0, respect_robots=False)

            first = scrape_company(config, fetcher, connection=connection)
            self.assertEqual(len(first.jobs), TOTAL)
            self.assertEqual(first.new_in_db, TOTAL)
            self.assertEqual(first.skipped_known, 0)

            second = scrape_company(config, fetcher, connection=connection)
            self.assertEqual(second.jobs, [])
            self.assertEqual(second.new_in_db, 0)
            self.assertEqual(second.skipped_known, TOTAL)

            from sqlalchemy import func, select

            from jobscraper.schema import jobs as jobs_table

            stored = connection.execute(select(func.count()).select_from(jobs_table)).scalar_one()
            self.assertEqual(stored, TOTAL)  # no duplicates
        finally:
            connection.close()

    @unittest.skipUnless(MYSQL_URL, "no MySQL reachable")
    def test_a_single_job_scrape_is_stored(self):
        from sqlalchemy import select

        from jobscraper import db
        from jobscraper.schema import jobs as jobs_table

        connection = self.fresh_database()
        try:
            company_id, source_id = db.add_company(
                connection, "Testco", "testco", f"{self.base}/careers", "generic"
            )
            config = CompanyConfig(
                url=f"{self.base}/careers", name="Testco",
                company_id=company_id, source_id=source_id,
            )
            result = scrape_one_job(
                config, f"{self.base}/careers/job/1",
                Fetcher(delay=0, respect_robots=False), connection=connection,
            )
            self.assertTrue(result.ok, result.error)
            self.assertEqual(result.new_in_db, 1)
            row = connection.execute(select(jobs_table)).one()
            self.assertEqual(row.title, "Engineer 1")
            self.assertEqual(row.company_id, company_id)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
