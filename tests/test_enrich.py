"""Field derivation: experience, location and seniority."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobscraper.enrich import (  # noqa: E402
    parse_experience,
    parse_locations,
    parse_place,
    parse_seniority,
)


class TestExperience(unittest.TestCase):
    def assertYears(self, text, minimum, maximum=None):
        result = parse_experience(text)
        self.assertEqual(result.minimum, minimum, f"min for {text!r} ({result.evidence!r})")
        self.assertEqual(result.maximum, maximum, f"max for {text!r}")

    def test_plus_form(self):
        self.assertYears("Requires 2+ years of experience in Java", 2)

    def test_range_form(self):
        self.assertYears("3-5 years of relevant experience", 3, 5)
        self.assertYears("3 to 5 years of relevant experience", 3, 5)

    def test_at_least_form(self):
        self.assertYears("Minimum of 8 years of professional experience", 8)
        self.assertYears("At least 6 years of hands-on experience", 6)

    def test_bare_years_with_experience_context(self):
        self.assertYears("5 years of experience building services", 5)

    def test_word_numbers(self):
        self.assertYears("Two years of relevant experience", 2)

    def test_highest_hard_requirement_wins(self):
        # The overall bar is what decides whether you can apply.
        self.assertYears(
            "2+ years experience with Python. 6+ years of overall engineering experience.", 6
        )

    def test_preferred_loses_to_required(self):
        self.assertYears("5+ years of experience required. 10 years of experience preferred.", 5)
        self.assertYears(
            "Ideally 8 years of experience, but 2+ years of relevant experience is required", 2
        )

    def test_preferred_used_when_nothing_else(self):
        self.assertYears("7 years of experience preferred", 7)

    def test_company_history_is_not_a_requirement(self):
        self.assertYears("Founded over 200 years ago, we have deep experience", None)
        self.assertYears("Grow your career over the years", None)

    def test_years_without_experience_context_ignored(self):
        self.assertYears("The programme runs for 2 years", None)

    def test_implausible_values_ignored(self):
        self.assertYears("99 years of experience", None)

    def test_empty(self):
        self.assertYears("", None)
        self.assertFalse(parse_experience("").known)

    def test_years_is_the_single_figure_worth_storing(self):
        """The top of a range, or the stated figure when it is open-ended."""
        self.assertEqual(parse_experience("3-5 years of experience required").years, 5)
        self.assertEqual(parse_experience("5+ years of experience required").years, 5)
        self.assertIsNone(parse_experience("no numbers here").years)


class TestPlace(unittest.TestCase):
    def test_long_postal_address_reduces_to_city(self):
        place = parse_place(
            "Parcel 9, Embassy Tech Village, Outer Ring Road, "
            "Deverabeesanhalli Village, Varthur Hobli, Bengaluru, IN-KA, 560103, IN"
        )
        self.assertEqual(place.city, "Bengaluru")
        self.assertEqual(place.region, "IN-KA")
        self.assertEqual(place.country, "IN")

    def test_trailing_postcode_is_stripped_from_the_city(self):
        """Workday sends a street address with no comma before the postcode."""
        place = parse_place(
            "Tower 02, Manyata Embassy Business Park, Outer Ring Rd, Bangalore 540065"
        )
        self.assertEqual(place.city, "Bangalore")
        self.assertEqual(parse_place("Bangalore 540065").city, "Bangalore")
        self.assertEqual(parse_place("London EC1A 1BB").city, "London")

    def test_city_state_country(self):
        self.assertEqual(parse_place("Mumbai, Maharashtra, India").city, "Mumbai")
        self.assertEqual(parse_place("Hyderabad, Telangana, India").city, "Hyderabad")

    def test_us_style(self):
        place = parse_place("Homewood, IL, United States")
        self.assertEqual((place.city, place.region), ("Homewood", "IL"))

    def test_country_first_ordering(self):
        place = parse_place("US, CA, Santa Clara")
        self.assertEqual((place.city, place.region, place.country), ("Santa Clara", "CA", "US"))

    def test_remote(self):
        place = parse_place("Remote (United States)")
        self.assertEqual((place.city, place.country), ("Remote", "United States"))
        self.assertEqual(parse_place("Remote - India").city, "Remote")

    def test_bare_city(self):
        self.assertEqual(parse_place("Pune").city, "Pune")

    def test_bare_country_is_not_a_city(self):
        place = parse_place("India")
        self.assertEqual(place.city, "")
        self.assertEqual(place.country, "India")

    def test_empty(self):
        self.assertEqual(parse_place("").city, "")

    def test_multiple_locations(self):
        places = parse_locations("Pune, Maharashtra, India | Bengaluru, Karnataka, India")
        self.assertEqual([p.city for p in places], ["Pune", "Bengaluru"])


class TestSeniority(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(parse_seniority("Senior Software Engineer"), "senior")
        self.assertEqual(parse_seniority("Lead Software Engineer"), "lead")
        self.assertEqual(parse_seniority("Software Engineering Intern"), "intern")
        self.assertEqual(parse_seniority("Director of Engineering"), "director")
        self.assertEqual(parse_seniority("Software Engineer III"), "senior")
        self.assertEqual(parse_seniority("Software Engineer"), "")

    def test_specific_beats_generic(self):
        # "Senior Lead" should read as lead, not senior.
        self.assertEqual(parse_seniority("Senior Lead Software Engineer"), "lead")

    def test_management_is_a_domain_not_a_level(self):
        """At a bank, "Management" is usually the business area."""
        for title in [
            "Data Engineer-Enterprise Content Management",
            "Wealth Management Advisor",
            "Software Engineer - Risk Management",
        ]:
            self.assertEqual(parse_seniority(title), "", title)
        self.assertEqual(parse_seniority("Engineering Manager"), "manager")

    def test_architect_is_its_own_level(self):
        self.assertEqual(parse_seniority("Application Architect-AI Integration"), "architect")
        self.assertEqual(parse_seniority("Principal Engineer"), "principal")


class TestWebsiteDerivation(unittest.TestCase):
    """A careers URL on the company's own domain names the company's website;
    one on an ATS vendor's domain does not."""

    def test_self_hosted_careers_page(self):
        from jobscraper.runner import derive_website

        self.assertEqual(
            derive_website("https://www.cohesity.com/careers/open-positions/"),
            "https://www.cohesity.com",
        )

    def test_ats_hosts_yield_nothing(self):
        from jobscraper.runner import derive_website

        for url in [
            "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/jobs",
            "https://target.wd5.myworkdayjobs.com/targetcareers",
            "https://boards.greenhouse.io/acme",
            "https://jobs.lever.co/acme",
        ]:
            self.assertEqual(derive_website(url), "", url)


if __name__ == "__main__":
    unittest.main(verbosity=2)
