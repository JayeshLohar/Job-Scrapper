"""CLI wiring: the three commands, and what `scrape` reads back out of the registry."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jobscraper import db  # noqa: E402
from jobscraper.cli import build_parser  # noqa: E402
from jobscraper.runner import CompanyConfig  # noqa: E402
from test_db import mysql_test_url  # noqa: E402

MYSQL_URL = mysql_test_url()


class TestParser(unittest.TestCase):
    def parse(self, *argv):
        return build_parser().parse_args(list(argv))

    def test_add_takes_name_short_form_and_url(self):
        args = self.parse(
            "add", "--name", "JPMorgan Chase", "--short", "jpmc",
            "--url", "https://jpmc.com/jobs",
        )
        self.assertEqual(
            (args.name, args.short, args.url),
            ("JPMorgan Chase", "jpmc", "https://jpmc.com/jobs"),
        )

    def test_add_needs_all_three(self):
        with self.assertRaises(SystemExit):
            self.parse("add", "--name", "JPMorgan Chase", "--short", "jpmc")

    def test_scrape_takes_a_short_form_or_an_id(self):
        self.assertEqual(self.parse("scrape", "--company", "jpmc").company, "jpmc")
        self.assertEqual(self.parse("scrape", "--company", "1").company, "1")
        self.assertIsNone(self.parse("scrape", "--company", "jpmc").url)

    def test_scrape_needs_a_company(self):
        with self.assertRaises(SystemExit):
            self.parse("scrape")

    def test_scrape_url_selects_a_single_job(self):
        args = self.parse("scrape", "--company", "jpmc", "--url", "https://jpmc.com/job/1")
        self.assertEqual(args.url, "https://jpmc.com/job/1")

    def test_remove_takes_a_company_and_a_confirmation_flag(self):
        args = self.parse("remove", "--company", "jpmc", "-y")
        self.assertEqual((args.company, args.yes), ("jpmc", True))

    def test_there_are_only_three_commands(self):
        for command in ("list", "status", "probe", "expire", "adapters", "company"):
            with self.subTest(command=command), self.assertRaises(SystemExit):
                self.parse(command)


@unittest.skipUnless(MYSQL_URL, "no MySQL reachable")
class TestRegistryResolution(unittest.TestCase):
    """`scrape jpmc` takes every crawl setting from the row `add` wrote."""

    def setUp(self):
        from jobscraper.schema import companies, jobs, sources

        self.conn = db.connect(MYSQL_URL)
        for table in (jobs, sources, companies):
            self.conn.execute(table.delete())
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def config_for(self, short: str) -> CompanyConfig:
        found = db.find_company(self.conn, short)
        return CompanyConfig(
            url=found["url"],
            name=found["name"],
            adapter=found["adapter"] or "",
            max_pages=found["max_pages"],
            render=bool(found["render"]),
            company_id=found["id"],
            source_id=found["source_id"],
        )

    def test_board_settings_come_from_the_registry(self):
        db.add_company(
            self.conn, "Acme", "acme", "https://acme.com/careers", "generic", max_pages=12
        )
        db.add_company(
            self.conn, "Beta", "beta", "https://beta.com/careers", "generic", render=True
        )
        self.conn.commit()

        acme = self.config_for("acme")
        self.assertEqual((acme.name, acme.max_pages, acme.render), ("Acme", 12, False))
        self.assertEqual(acme.adapter, "generic")
        self.assertIsNotNone(acme.source_id)
        self.assertTrue(self.config_for("beta").render)

    def test_an_unknown_short_form_resolves_to_nothing(self):
        self.assertIsNone(db.find_company(self.conn, "nope"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
