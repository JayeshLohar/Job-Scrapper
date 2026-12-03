"""Database behaviour: the registry, stored postings and the lifecycle.

Runs against MySQL - `JOBSCRAPER_TEST_DB_URL`, or the `JOBSCRAPER_DB_URL` from
`.env` with `_test` appended to the database name, so a test run never touches
real scraped data. Skipped when no MySQL is reachable.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func, select, text  # noqa: E402

from jobscraper import db  # noqa: E402
from jobscraper.models import Job  # noqa: E402
from jobscraper.schema import (  # noqa: E402
    companies,
    job_descriptions,
    job_locations,
    jobs,
    locations,
    scrape_runs,
    sources,
)


def make_job(**overrides) -> Job:
    defaults = dict(
        company="JPMC",
        job_id="210753695",
        title="Software Engineer III",
        url="https://example.com/job/210753695",
        location="Bengaluru, Karnataka, India",
        description_text="Requires 3+ years of experience with Java and AWS.",
    )
    return Job(**{**defaults, **overrides}).enrich()


def mysql_test_url() -> str | None:
    """A throwaway MySQL database, if one can be reached."""
    explicit = os.environ.get("JOBSCRAPER_TEST_DB_URL")
    if explicit:
        return explicit
    db._load_dotenv()
    url = os.environ.get("JOBSCRAPER_DB_URL", "")
    if not url.startswith("mysql"):
        return None
    base, _, tail = url.partition("?")
    test_url = f"{base}_test" + (f"?{tail}" if tail else "")
    try:
        server = base.rsplit("/", 1)[0]
        engine = create_engine(server + ("?" + tail if tail else ""))
        with engine.connect() as connection:
            name = base.rsplit("/", 1)[1] + "_test"
            connection.execute(text(f"CREATE DATABASE IF NOT EXISTS `{name}`"))
            connection.commit()
        engine.dispose()
        return test_url
    except Exception:
        return None


MYSQL_URL = mysql_test_url()


@unittest.skipUnless(MYSQL_URL, "no MySQL reachable")
class TestDatabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = MYSQL_URL

    def setUp(self):
        self.conn = db.connect(self.url)
        # Start from a clean slate without dropping the schema.
        for table in (
            job_locations, job_descriptions, scrape_runs, jobs, sources,
            locations, companies,
        ):
            self.conn.execute(table.delete())
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def count(self, table) -> int:
        return int(self.conn.execute(select(func.count()).select_from(table)).scalar_one())

    def add(self, name="JPMC", short="jpmc", url="https://a", adapter="", **kwargs):
        return db.add_company(self.conn, name, short, url, adapter, **kwargs)

    # ------------------------------------------------------------- registry

    def test_company_and_source_are_separate_rows(self):
        company_id, source_id = self.add(url="https://a/jobs?loc=India", adapter="oraclecloud")
        self.assertEqual(self.count(companies), 1)
        self.assertEqual(self.count(sources), 1)
        row = self.conn.execute(select(sources).where(sources.c.id == source_id)).one()
        self.assertEqual(row.adapter, "oraclecloud")
        self.assertEqual(row.company_id, company_id)

    def test_short_name_is_stored_and_looked_up(self):
        company_id, source_id = self.add("JPMorgan Chase", "jpmc", "https://a/jobs")
        found = db.find_company(self.conn, "jpmc")
        self.assertEqual(found["id"], company_id)
        self.assertEqual(found["name"], "JPMorgan Chase")
        self.assertEqual(found["short_name"], "jpmc")
        self.assertEqual((found["url"], found["source_id"]), ("https://a/jobs", source_id))

    def test_the_full_name_also_finds_the_company(self):
        self.add("JPMorgan Chase", "jpmc")
        self.assertIsNotNone(db.find_company(self.conn, "JPMorgan Chase"))

    def test_the_company_id_also_finds_the_company(self):
        company_id, _ = self.add("JPMorgan Chase", "jpmc")
        self.assertEqual(db.find_company(self.conn, str(company_id))["short_name"], "jpmc")

    def test_a_numeric_short_form_is_not_shadowed_by_a_row_id(self):
        """`--company 2024` must find the company short-formed 2024, even if
        some other company happens to be row 2024."""
        self.add("Class of 2024", "2024")
        self.assertEqual(db.find_company(self.conn, "2024")["name"], "Class of 2024")

    def test_an_unknown_short_name_finds_nothing(self):
        self.add("JPMorgan Chase", "jpmc")
        self.assertIsNone(db.find_company(self.conn, "acme"))

    def test_re_adding_replaces_the_board_rather_than_adding_one(self):
        """Fixing a wrong URL is just `add` again - the old board must not
        stay behind, still being scraped."""
        first_company, first_source = self.add(url="https://wrong")
        second_company, second_source = self.add(url="https://right")
        self.assertEqual(first_company, second_company)
        self.assertEqual(first_source, second_source)
        self.assertEqual(self.count(sources), 1)
        self.assertEqual(
            self.conn.execute(select(sources.c.url)).scalar_one(), "https://right"
        )

    def test_re_adding_can_rename_and_reshorten(self):
        company_id, _ = self.add("JPMC", "jpmc")
        again, _ = db.add_company(self.conn, "JPMorgan Chase", "jpmc", "https://a")
        self.assertEqual(again, company_id)
        row = self.conn.execute(select(companies)).one()
        self.assertEqual((row.name, row.short_name), ("JPMorgan Chase", "jpmc"))

    def test_website_is_stored(self):
        self.add("Cohesity", "cohesity", "https://www.cohesity.com/careers/",
                 website="https://www.cohesity.com")
        self.assertEqual(
            self.conn.execute(select(companies.c.website)).scalar_one(),
            "https://www.cohesity.com",
        )

    def test_a_known_website_is_never_blanked(self):
        self.add(website="https://www.jpmorganchase.com")
        self.add(website="")  # a later re-add that could not derive one
        self.assertEqual(
            self.conn.execute(select(companies.c.website)).scalar_one(),
            "https://www.jpmorganchase.com",
        )

    def test_source_filters_are_stored(self):
        self.add(adapter="oraclecloud", filters={"location": "India"})
        self.assertIn("India", self.conn.execute(select(sources.c.filters)).scalar_one())

    # ------------------------------------------------------------- job rows

    def test_store_job_round_trip(self):
        company_id, source_id = self.add(adapter="oraclecloud")
        self.assertTrue(db.store_job(self.conn, company_id, make_job(), source_id))
        row = self.conn.execute(select(jobs)).one()
        self.assertEqual(row.external_id, "210753695")
        self.assertEqual(row.lifecycle_status, "open")
        self.assertEqual(row.source_id, source_id)
        self.assertEqual(float(row.max_experience_years), 3.0)
        # The long text lives in its own table.
        self.assertNotIn("description", jobs.c.keys())
        place = self.conn.execute(
            select(locations).where(locations.c.id == row.primary_location_id)
        ).one()
        self.assertEqual((place.city, place.region, place.country),
                         ("Bengaluru", "Karnataka", "India"))

    def test_a_stated_range_stores_the_top_of_it(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id,
                     make_job(description_text="We want 3-5 years of experience."))
        self.assertEqual(
            float(self.conn.execute(select(jobs.c.max_experience_years)).scalar_one()), 5.0
        )

    def test_unstated_experience_is_null(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(description_text="No numbers here."))
        self.assertIsNone(self.conn.execute(select(jobs.c.max_experience_years)).scalar_one())

    def test_a_rejected_posting_is_stored_and_flagged(self):
        """Rejected postings are kept, so you can see what was filtered out."""
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(
            job_id="1", title="Lead Software Engineer",
            description_text="Requires 10+ years of experience.",
        ))
        row = self.conn.execute(select(jobs)).one()
        self.assertTrue(row.is_rejected)
        self.assertIn("10 years", row.rejection_reason)

    def test_an_acceptable_posting_is_not_flagged(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job())  # 3 years, plain title
        row = self.conn.execute(select(jobs)).one()
        self.assertFalse(row.is_rejected)
        self.assertIsNone(row.rejection_reason)

    def test_open_jobs_hides_rejected_postings(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="keep"))
        db.store_job(self.conn, company_id, make_job(
            job_id="drop", title="Director of Engineering",
        ))
        self.assertEqual(
            [r.external_id for r in self.conn.execute(text("SELECT * FROM open_jobs"))],
            ["keep"],
        )
        rejected = self.conn.execute(text("SELECT * FROM rejected_jobs")).one()
        self.assertEqual(rejected.external_id, "drop")
        self.assertIn("director", rejected.rejection_reason)

    def test_external_id_falls_back_to_a_url_hash(self):
        """Generic crawls have no board id, so the URL hash stands in."""
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="", url="https://acme.com/j/1"))
        self.assertTrue(self.conn.execute(select(jobs.c.external_id)).scalar_one())

    def test_dates_are_stored_as_real_dates(self):
        company_id, _ = self.add()
        job = make_job(posted_at="2026-08-20", apply_by="2026-08-27T04:00:00+00:00")
        db.store_job(self.conn, company_id, job)
        row = self.conn.execute(select(jobs)).one()
        self.assertEqual(row.posted_date.isoformat(), "2026-08-20")
        self.assertEqual(row.apply_by_date.isoformat(), "2026-08-27")

    def test_second_store_updates_rather_than_duplicates(self):
        company_id, _ = self.add()
        self.assertTrue(db.store_job(self.conn, company_id, make_job()))
        self.assertFalse(db.store_job(self.conn, company_id, make_job(title="Retitled")))
        self.assertEqual(self.count(jobs), 1)
        self.assertEqual(self.conn.execute(select(jobs.c.title)).scalar_one(), "Retitled")

    def test_same_job_id_across_companies_is_allowed(self):
        a, _ = self.add("JPMC", "jpmc", "https://a")
        b, _ = self.add("Acme", "acme", "https://b")
        db.store_job(self.conn, a, make_job())
        db.store_job(self.conn, b, make_job(company="Acme"))
        self.assertEqual(self.count(jobs), 2)

    def test_known_keys_lists_what_is_stored(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="1"))
        db.store_job(self.conn, company_id, make_job(job_id="2"))
        self.assertEqual(db.known_keys(self.conn, company_id), {"1", "2"})

    # ---------------------------------------------------- split-out tables

    def test_description_lives_in_its_own_table(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job())
        row = self.conn.execute(select(job_descriptions)).one()
        self.assertIn("3+ years of experience", row.description)

    def test_description_is_replaced_not_duplicated(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job())
        db.store_job(self.conn, company_id, make_job(description_text="Rewritten."))
        self.assertEqual(self.count(job_descriptions), 1)
        self.assertEqual(
            self.conn.execute(select(job_descriptions.c.description)).scalar_one(), "Rewritten."
        )

    def test_multiple_locations_are_rows_with_one_primary(self):
        company_id, _ = self.add("NVIDIA", "nvidia")
        job = make_job(location="Pune, Maharashtra, India | Bengaluru, Karnataka, India")
        db.store_job(self.conn, company_id, job)
        rows = self.conn.execute(
            select(locations.c.city, job_locations.c.is_primary).join_from(
                job_locations, locations, locations.c.id == job_locations.c.location_id
            )
        ).all()
        self.assertEqual({r.city for r in rows}, {"Pune", "Bengaluru"})
        self.assertEqual(sum(1 for r in rows if r.is_primary), 1)
        self.assertEqual(self.count(locations), 2)

    def test_locations_are_shared_between_jobs(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="1"))
        db.store_job(self.conn, company_id, make_job(job_id="2"))
        self.assertEqual(self.count(locations), 1)  # stored once, referenced twice
        self.assertEqual(self.count(job_locations), 2)

    # ---------------------------------------------------------- lifecycle

    def test_close_missing_marks_delisted_postings_closed(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="1"))
        db.store_job(self.conn, company_id, make_job(job_id="2"))

        self.assertEqual(db.close_missing(self.conn, company_id, {"1"}), 1)
        still_open = set(
            self.conn.execute(
                select(jobs.c.external_id).where(jobs.c.lifecycle_status == "open")
            ).scalars()
        )
        self.assertEqual(still_open, {"1"})
        self.assertEqual(self.count(jobs), 2)  # kept, just closed

    def test_expire_stale_jobs_uses_the_apply_by_date(self):
        from datetime import date

        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="past", apply_by="2026-01-10"))
        db.store_job(self.conn, company_id, make_job(job_id="future", apply_by="2099-01-01"))
        db.store_job(self.conn, company_id, make_job(job_id="none"))  # no deadline

        self.assertEqual(db.expire_stale_jobs(self.conn, today=date(2026, 6, 1)), 1)
        expired = self.conn.execute(
            select(jobs.c.external_id).where(jobs.c.lifecycle_status == "expired")
        ).scalars().all()
        self.assertEqual(expired, ["past"])
        # Running it again changes nothing.
        self.assertEqual(db.expire_stale_jobs(self.conn, today=date(2026, 6, 1)), 0)

    def test_a_returning_posting_reopens(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="1"))
        db.close_missing(self.conn, company_id, set())
        self.assertEqual(self.conn.execute(select(jobs.c.lifecycle_status)).scalar_one(), "closed")
        db.store_job(self.conn, company_id, make_job(job_id="1"))
        self.assertEqual(self.conn.execute(select(jobs.c.lifecycle_status)).scalar_one(), "open")

    # ------------------------------------------------------------- readers

    def test_run_history_is_recorded(self):
        company_id, source_id = self.add(adapter="oraclecloud")
        run_id = db.start_run(self.conn, company_id, "oraclecloud", source_id)
        db.finish_run(self.conn, run_id, seen=114, stored=114, new_jobs=30)
        row = self.conn.execute(select(scrape_runs)).one()
        self.assertEqual((row.seen, row.stored, row.new_jobs), (114, 114, 30))
        self.assertIsNotNone(row.finished_at)

    def test_counts(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job(job_id="1"))
        db.store_job(self.conn, company_id, make_job(job_id="2"))
        db.close_missing(self.conn, company_id, {"1"})
        self.assertEqual(db.counts(self.conn, company_id),
                         {"stored": 2, "open": 1, "expired": 1})

    def test_deleting_a_job_cleans_up_its_children(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job())
        job_id = self.conn.execute(select(jobs.c.id)).scalar_one()
        self.conn.execute(jobs.delete().where(jobs.c.id == job_id))
        for table in (job_locations, job_descriptions):
            self.assertEqual(self.count(table), 0, table.name)
        # The location itself survives - other jobs may reference it.
        self.assertEqual(self.count(locations), 1)

    def test_removing_a_company_cascades(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job())
        db.remove_company(self.conn, company_id)
        self.assertEqual(self.count(jobs), 0)
        self.assertEqual(self.count(sources), 0)

    def test_reposted_role_reuses_content_hash(self):
        self.assertEqual(make_job(job_id="1").content_hash(), make_job(job_id="2").content_hash())
        self.assertNotEqual(
            make_job(job_id="1").content_hash(),
            make_job(job_id="3", title="Data Engineer").content_hash(),
        )

    def test_the_views_are_queryable(self):
        company_id, _ = self.add()
        db.store_job(self.conn, company_id, make_job())
        row = self.conn.execute(text("SELECT * FROM open_jobs")).one()
        self.assertEqual(row.short_name, "jpmc")
        detail = self.conn.execute(text("SELECT * FROM job_details")).one()
        self.assertIn("3+ years", detail.description)
        self.assertEqual(int(detail.location_count), 1)


class TestUrlResolution(unittest.TestCase):
    def test_explicit_url_wins(self):
        self.assertEqual(db.resolve_url("mysql+pymysql://a/b"), "mysql+pymysql://a/b")

    def test_non_mysql_url_is_refused(self):
        with self.assertRaises(db.NotConfigured):
            db.create_engine_for("sqlite:///x.db")

    def test_password_is_masked_for_display(self):
        masked = db.safe_url("mysql+pymysql://jobscraper:s3cr3t@127.0.0.1:3306/jobscraper")
        self.assertNotIn("s3cr3t", masked)
        self.assertIn("jobscraper", masked)


if __name__ == "__main__":
    unittest.main(verbosity=2)
