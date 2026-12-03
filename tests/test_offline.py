"""Offline tests - no network. Run with: python -m unittest discover tests"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobscraper.adapters import detect  # noqa: E402
from jobscraper.adapters.ashby import AshbyAdapter  # noqa: E402
from jobscraper.adapters.generic import GenericAdapter  # noqa: E402
from jobscraper.adapters.greenhouse import GreenhouseAdapter  # noqa: E402
from jobscraper.adapters.lever import LeverAdapter  # noqa: E402
from jobscraper.adapters.workday import WorkdayAdapter  # noqa: E402
from jobscraper.extract import job_from_html, looks_like_job_page  # noqa: E402
from jobscraper.pagination import Paginator  # noqa: E402
from jobscraper.utils import (  # noqa: E402
    epoch_ms_to_iso,
    format_salary,
    html_to_text,
    normalise_url,
)


class TestDetection(unittest.TestCase):
    def test_greenhouse_url(self):
        match = GreenhouseAdapter.match("https://boards.greenhouse.io/acmecorp")
        self.assertIsNotNone(match)
        self.assertEqual(match.params["token"], "acmecorp")

    def test_greenhouse_embed_in_html(self):
        markup = '<iframe src="https://boards.greenhouse.io/embed/job_board?for=acmecorp">'
        match = GreenhouseAdapter.match("https://acme.com/careers", markup)
        self.assertEqual(match.params["token"], "acmecorp")

    def test_lever_url(self):
        self.assertEqual(LeverAdapter.match("https://jobs.lever.co/acme/").params["token"], "acme")

    def test_ashby_url(self):
        self.assertEqual(AshbyAdapter.match("https://jobs.ashbyhq.com/Acme").params["org"], "Acme")

    def test_workday_url(self):
        match = WorkdayAdapter.match("https://acme.wd5.myworkdayjobs.com/en-US/External_Careers")
        self.assertEqual(match.params["tenant"], "acme")
        self.assertEqual(match.params["site"], "External_Careers")

    def test_workday_deep_link_trims_to_site(self):
        match = WorkdayAdapter.match(
            "https://acme.wd5.myworkdayjobs.com/en-US/External_Careers/job/Remote/Engineer_R-1"
        )
        self.assertEqual(match.params["site"], "External_Careers")

    def test_unknown_site_falls_back_to_generic(self):
        adapter, match, _ = detect("https://acme.com/careers", fetcher=None, allow_fetch=False)
        self.assertIs(adapter, GenericAdapter)
        self.assertEqual(match.adapter, "generic")


class TestPagination(unittest.TestCase):
    def test_rel_next(self):
        markup = '<a href="/jobs?page=2" rel="next">2</a>'
        paginator = Paginator("https://acme.com/jobs")
        self.assertEqual(
            paginator.next_url(markup, "https://acme.com/jobs", 0),
            "https://acme.com/jobs?page=2",
        )
        self.assertEqual(paginator.strategy, "rel-next")

    def test_next_by_text(self):
        markup = '<a href="/jobs/page/2">Next ›</a>'
        paginator = Paginator("https://acme.com/jobs")
        self.assertEqual(
            paginator.next_url(markup, "https://acme.com/jobs", 0),
            "https://acme.com/jobs/page/2",
        )

    def test_disabled_next_anchor_ends_pagination(self):
        markup = '<a class="next disabled" href="/jobs?page=3">Next</a>'
        paginator = Paginator("https://acme.com/jobs?page=3")
        paginator.mark("https://acme.com/jobs?page=3")
        self.assertEqual(paginator.next_url(markup, "https://acme.com/jobs?page=3", 2), "")

    def test_inert_next_span_ends_pagination(self):
        markup = '<nav><span class="next">Next ›</span></nav>'
        paginator = Paginator("https://acme.com/jobs?page=3")
        self.assertEqual(paginator.next_url(markup, "https://acme.com/jobs?page=3", 2), "")

    def test_bootstrap_disabled_pager_ends_pagination(self):
        markup = '<li class="page-item next disabled"><a class="page-link" href="#">Next</a></li>'
        paginator = Paginator("https://acme.com/jobs?page=5")
        self.assertEqual(paginator.next_url(markup, "https://acme.com/jobs?page=5", 4), "")

    def test_enabled_next_still_wins_over_disabled_check(self):
        markup = (
            '<li class="page-item prev disabled"><span>Previous</span></li>'
            '<a class="next" href="/jobs?page=2">Next</a>'
        )
        paginator = Paginator("https://acme.com/jobs")
        self.assertEqual(
            paginator.next_url(markup, "https://acme.com/jobs", 0),
            "https://acme.com/jobs?page=2",
        )

    def test_param_increment_preserves_the_url(self):
        """Filters on the URL must survive pagination untouched."""
        paginator = Paginator("https://acme.com/jobs?loc=India&p=1")
        self.assertEqual(
            paginator.next_url("<html></html>", "https://acme.com/jobs?loc=India&p=1", 1),
            "https://acme.com/jobs?loc=India&p=2",
        )

    def test_param_is_appended_when_absent(self):
        paginator = Paginator("https://acme.com/jobs?loc=India")
        self.assertEqual(
            paginator.next_url("<html></html>", "https://acme.com/jobs?loc=India", 0),
            "https://acme.com/jobs?loc=India&page=2",
        )

    def test_offset_increment(self):
        paginator = Paginator("https://acme.com/jobs?offset=20")
        self.assertEqual(
            paginator.next_url(
                "<html></html>", "https://acme.com/jobs?offset=20", 1, per_page_guess=20
            ),
            "https://acme.com/jobs?offset=40",
        )

    def test_visited_pages_are_not_revisited(self):
        markup = '<a href="/jobs?page=2" rel="next">2</a>'
        paginator = Paginator("https://acme.com/jobs")
        paginator.mark("https://acme.com/jobs?page=2")
        self.assertNotEqual(
            paginator.next_url(markup, "https://acme.com/jobs", 0),
            "https://acme.com/jobs?page=2",
        )

    def test_path_increment(self):
        paginator = Paginator("https://acme.com/careers/page/2")
        self.assertEqual(
            paginator.next_url("<html></html>", "https://acme.com/careers/page/2", 1),
            "https://acme.com/careers/page/3",
        )


JSONLD_PAGE = """
<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"JobPosting",
 "title":"Senior Data Engineer",
 "datePosted":"2026-07-01",
 "employmentType":"FULL_TIME",
 "hiringOrganization":{"@type":"Organization","name":"Acme"},
 "jobLocation":{"@type":"Place","address":{"addressLocality":"Pune",
   "addressRegion":"MH","addressCountry":"India"}},
 "baseSalary":{"@type":"MonetaryAmount","currency":"INR",
   "value":{"@type":"QuantitativeValue","minValue":2000000,
            "maxValue":3000000,"unitText":"YEAR"}},
 "description":"<p>Build pipelines.</p><ul><li>Python</li></ul>"}
</script></head><body><h1>Senior Data Engineer</h1></body></html>
"""


class TestExtraction(unittest.TestCase):
    def test_jsonld(self):
        job = job_from_html(JSONLD_PAGE, "https://acme.com/jobs/42")
        self.assertEqual(job.title, "Senior Data Engineer")
        self.assertEqual(job.company, "Acme")
        self.assertEqual(job.location, "Pune, MH, India")
        self.assertEqual(job.employment_type, "FULL_TIME")
        self.assertEqual(job.salary, "2000000 - 3000000 INR / year")
        self.assertIn("Build pipelines", job.description_text)
        self.assertEqual(job.source, "jsonld")

    def test_jsonld_gaps_filled_from_dom(self):
        # schema.org JobPosting has no department field, so the DOM must supply it.
        markup = JSONLD_PAGE.replace(
            "</head>",
            "</head><body><dl><dt>Team</dt><dd>Platform Infrastructure</dd></dl></body>",
        )
        job = job_from_html(markup, "https://acme.com/jobs/42")
        self.assertEqual(job.source, "jsonld")
        self.assertEqual(job.department, "Platform Infrastructure")
        self.assertEqual(job.location, "Pune, MH, India")  # JSON-LD value kept

    def test_html_fallback(self):
        markup = """
        <html><body><h1>Backend Engineer | Acme</h1>
        <dl><dt>Location</dt><dd>Bengaluru</dd>
            <dt>Department</dt><dd>Platform</dd></dl>
        <div class="job-description"><p>%s</p></div>
        <a href="/apply/7">Apply now</a></body></html>
        """ % ("We need someone to own the API. " * 20)
        job = job_from_html(markup, "https://acme.com/jobs/7")
        self.assertEqual(job.title, "Backend Engineer")
        self.assertEqual(job.location, "Bengaluru")
        self.assertEqual(job.department, "Platform")
        self.assertEqual(job.apply_url, "https://acme.com/apply/7")

    def test_jsonld_page_always_qualifies(self):
        self.assertTrue(looks_like_job_page(JSONLD_PAGE))

    def test_three_signals_qualify(self):
        self.assertTrue(
            looks_like_job_page("<p>Apply now.</p><h2>Responsibilities</h2><h2>Qualifications</h2>")
        )

    def test_two_signals_are_not_enough(self):
        # A culture page saying "submit your application" and "day to day" is
        # not a posting - this is the exact shape that leaked through before.
        self.assertFalse(
            looks_like_job_page(
                "<h1>Working here is not for everyone</h1>"
                "<p>Think about your day to day, then submit your application.</p>"
            )
        )

    def test_unrelated_page_rejected(self):
        self.assertFalse(looks_like_job_page("<p>Our cookie policy</p>"))

    def test_multi_span_heading_keeps_word_boundaries(self):
        markup = (
            "<h1><span>Compatibility</span><span>Working at Acme</span></h1>"
            "<div class='description'><p>%s</p></div>" % ("Text. " * 60)
        )
        self.assertEqual(
            job_from_html(markup, "https://acme.com/x").title, "Compatibility Working at Acme"
        )

    def test_fingerprint_is_stable_and_distinct(self):
        a = job_from_html(JSONLD_PAGE, "https://acme.com/jobs/42")
        b = job_from_html(JSONLD_PAGE, "https://acme.com/jobs/42")
        c = job_from_html(JSONLD_PAGE, "https://acme.com/jobs/43")
        self.assertEqual(a.fingerprint(), b.fingerprint())
        self.assertNotEqual(a.fingerprint(), c.fingerprint())


LISTING_PAGE = """
<html><body>
<div class="job-card"><a href="/careers/senior-engineer-101">Senior Engineer</a>
  <span class="job-location">Remote - India</span>
  <span class="job-department">Engineering</span></div>
<div class="job-card"><a href="/careers/analyst-102">Analyst</a>
  <span class="job-location">Pune</span></div>
<a href="/privacy">Privacy policy</a>
<a href="https://twitter.com/acme">Twitter</a>
<a href="/careers?page=2" rel="next">Next</a>
</body></html>
"""


class TestGenericListing(unittest.TestCase):
    def setUp(self):
        self.adapter = GenericAdapter(
            fetcher=None, company="Acme", source_url="https://acme.com/careers"
        )

    def _links(self):
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(LISTING_PAGE, "lxml")
        return self.adapter._candidate_links(soup, "https://acme.com/careers")

    def test_finds_job_links_only(self):
        urls = [url for url, _ in self._links()]
        self.assertIn("https://acme.com/careers/senior-engineer-101", urls)
        self.assertIn("https://acme.com/careers/analyst-102", urls)
        self.assertNotIn("https://acme.com/privacy", urls)
        self.assertNotIn("https://twitter.com/acme", urls)

    def test_offsite_and_self_links_excluded(self):
        self.assertNotIn("https://acme.com/careers", [url for url, _ in self._links()])

    def test_listing_row_metadata(self):
        links = dict(self._links())
        anchor = links["https://acme.com/careers/senior-engineer-101"]
        job = self.adapter._job_from_listing(
            "https://acme.com/careers/senior-engineer-101", anchor
        )
        self.assertEqual(job.title, "Senior Engineer")
        self.assertEqual(job.location, "Remote - India")
        self.assertEqual(job.department, "Engineering")


class TestUrlNormalisation(unittest.TestCase):
    """Quoting a URL *and* backslash-escaping it leaves the backslashes in."""

    def test_shell_escapes_are_removed(self):
        self.assertEqual(
            normalise_url(r"https://x.com/jobs\?a\=1\&b\=2"), "https://x.com/jobs?a=1&b=2"
        )

    def test_clean_url_is_untouched(self):
        url = "https://x.com/jobs?a=1&b=2"
        self.assertEqual(normalise_url(url), url)

    def test_percent_encoding_survives(self):
        self.assertEqual(normalise_url(r"https://x.com/j\?f\=1%3B2"), "https://x.com/j?f=1%3B2")

    def test_surrounding_quotes_and_whitespace_stripped(self):
        self.assertEqual(normalise_url("  'https://x.com/j'  "), "https://x.com/j")


class TestUtils(unittest.TestCase):
    def test_html_to_text_unescapes_greenhouse_style(self):
        self.assertEqual(html_to_text("&lt;p&gt;Hello&lt;/p&gt;"), "Hello")

    def test_html_to_text_keeps_list_breaks(self):
        self.assertEqual(html_to_text("<ul><li>A</li><li>B</li></ul>"), "A\nB")

    def test_epoch_ms(self):
        self.assertTrue(epoch_ms_to_iso(1750000000000).startswith("2025-"))
        self.assertEqual(epoch_ms_to_iso(None), "")

    def test_salary_formatting(self):
        self.assertEqual(format_salary(100, 200, "usd", "YEAR"), "100 - 200 USD / year")
        self.assertEqual(format_salary(None, None, "USD", "YEAR"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
