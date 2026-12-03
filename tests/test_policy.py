"""The reject rule: the years cutoff, and the job-title pattern."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobscraper.policy import judge  # noqa: E402


class TestYearsCutoff(unittest.TestCase):
    """A cutoff, not a maximum: reject at or above REJECT_FROM_YEARS (4)."""

    def test_below_the_cutoff_is_kept(self):
        self.assertEqual(judge("Software Engineer", 3), "")

    def test_at_the_cutoff_is_rejected(self):
        self.assertIn("4 years", judge("Software Engineer", 4))

    def test_above_the_cutoff_is_rejected(self):
        self.assertIn("10 years", judge("Software Engineer", 10))

    def test_unstated_years_are_kept(self):
        self.assertEqual(judge("Software Engineer", None), "")

    def test_a_decimal_out_of_the_database_works(self):
        self.assertIn("10 years", judge("Software Engineer", Decimal("10.0")))
        self.assertEqual(judge("Software Engineer", Decimal("3.0")), "")


class TestTitlePattern(unittest.TestCase):
    """Catches senior roles that state no number - most boards do not."""

    def test_senior_titles_are_rejected(self):
        for title in [
            "Lead Software Engineer",
            "Sr Lead Software Engineer - Java",
            "Staff Engineer",
            "Principal Engineer",
            "Manager of Software Engineering",
            "Director of Software Engineering",
            "VP - Sr Lead Data Engineer (Snowflake)",
            "Head of Platform",
        ]:
            with self.subTest(title=title):
                self.assertNotEqual(judge(title, None), "", title)

    def test_ordinary_titles_are_kept(self):
        for title in [
            "Software Engineer",
            "Software Engineer III",
            "Senior Software Engineer",
            "Application Architect-AI Integration",
            "Data Engineer",
        ]:
            with self.subTest(title=title):
                self.assertEqual(judge(title, None), "", title)

    def test_management_as_a_domain_is_not_a_level(self):
        """"Wealth Management" is a business area; the \\b stops it matching."""
        for title in [
            "Data Engineer-Enterprise Content Management",
            "Wealth Management Advisor",
            "Software Engineer - Risk Management",
        ]:
            with self.subTest(title=title):
                self.assertEqual(judge(title, None), "", title)

    def test_stated_years_win_as_the_reason(self):
        """A lead role that also states 10 years reports the number, which is
        the more specific fact."""
        reason = judge("Lead Software Engineer", 10)
        self.assertIn("10 years", reason)
        self.assertNotIn("lead", reason)


if __name__ == "__main__":
    unittest.main(verbosity=2)
