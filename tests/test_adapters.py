"""Field-mapping tests for the ATS adapters, using canned API payloads.

Payload shapes mirror what each vendor's public board API actually returns.
These run offline; live behaviour is exercised by hand via `jobscraper probe`.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobscraper.adapters.ashby import AshbyAdapter  # noqa: E402
from jobscraper.adapters.bamboohr import BambooHRAdapter  # noqa: E402
from jobscraper.adapters.base import Options  # noqa: E402
from jobscraper.adapters.greenhouse import GreenhouseAdapter  # noqa: E402
from jobscraper.adapters.ibm import IBMAdapter  # noqa: E402
from jobscraper.adapters.oraclecloud import OracleCloudAdapter  # noqa: E402
from jobscraper.adapters.recruitee import RecruiteeAdapter  # noqa: E402
from jobscraper.adapters.smartrecruiters import SmartRecruitersAdapter  # noqa: E402
from jobscraper.adapters.workable import WorkableAdapter  # noqa: E402
from jobscraper.adapters.workday import WorkdayAdapter  # noqa: E402


class FakeFetcher:
    """Serves canned payloads and records every URL requested."""

    def __init__(self, responses: dict[str, object]):
        self.responses = responses
        self.calls: list = []

    def _lookup(self, url: str):
        self.calls.append(url)
        for key, value in self.responses.items():
            if key in url:
                return value
        raise KeyError(f"no canned response for {url}")

    def get_json(self, url, **kwargs):
        return self._lookup(url)

    def post_json(self, url, body, **kwargs):
        self.calls.append(f"BODY:{json.dumps(body, sort_keys=True)}")
        return self._lookup(url)

    def get_text(self, url, **kwargs):
        return self._lookup(url)


def run(adapter_cls, responses, params, **option_kwargs):
    fetcher = FakeFetcher(responses)
    adapter = adapter_cls(
        fetcher=fetcher,
        company="Acme",
        source_url="https://acme.com/careers",
        params=params,
        options=Options(**option_kwargs),
    )
    return list(adapter.fetch_jobs()), fetcher


class TestGreenhouse(unittest.TestCase):
    def test_fields(self):
        payload = {
            "jobs": [
                {
                    "id": 42,
                    "title": "Data Engineer",
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
                    "updated_at": "2026-05-01T10:00:00-04:00",
                    "location": {"name": "Remote - India"},
                    "departments": [{"name": "Data"}, {"name": "Platform"}],
                    "content": "&lt;p&gt;Build pipelines.&lt;/p&gt;",
                }
            ]
        }
        jobs, fetcher = run(GreenhouseAdapter, {"boards-api": payload}, {"token": "acme"})
        job = jobs[0]
        self.assertEqual(job.title, "Data Engineer")
        self.assertEqual(job.job_id, "42")
        self.assertEqual(job.department, "Data, Platform")
        self.assertEqual(job.description_text, "Build pipelines.")
        self.assertIn("content=true", fetcher.calls[0])


class TestAshby(unittest.TestCase):
    def test_fields_and_unlisted_filtered(self):
        payload = {
            "jobs": [
                {
                    "id": "abc",
                    "title": "SRE",
                    "location": "Pune",
                    "secondaryLocations": [{"location": "Bengaluru"}],
                    "department": "Infra",
                    "employmentType": "FullTime",
                    "publishedAt": "2026-04-01T00:00:00Z",
                    "jobUrl": "https://jobs.ashbyhq.com/acme/abc",
                    "applyUrl": "https://jobs.ashbyhq.com/acme/abc/application",
                    "descriptionHtml": "<p>Keep it up.</p>",
                    "compensation": {"compensationTierSummary": "₹40L – ₹60L"},
                    "isListed": True,
                },
                {"id": "hidden", "title": "Secret", "isListed": False},
            ]
        }
        jobs, _ = run(AshbyAdapter, {"posting-api": payload}, {"org": "acme"})
        self.assertEqual([j.title for j in jobs], ["SRE"])
        self.assertEqual(jobs[0].location, "Pune | Bengaluru")
        self.assertEqual(jobs[0].salary, "₹40L – ₹60L")


class TestWorkday(unittest.TestCase):
    """A careers page often links to the board's *login* page, not the board."""

    def test_site_is_the_first_path_segment(self):
        m = WorkdayAdapter.match("https://target.wd5.myworkdayjobs.com/targetcareers/login")
        self.assertEqual(m.params["site"], "targetcareers")

    def test_bare_site(self):
        m = WorkdayAdapter.match("https://target.wd5.myworkdayjobs.com/targetcareers")
        self.assertEqual(m.params["site"], "targetcareers")

    def test_a_login_only_url_is_not_a_board(self):
        self.assertIsNone(WorkdayAdapter.match("https://target.wd5.myworkdayjobs.com/login"))

    def test_a_login_link_in_markup_does_not_become_a_facet(self):
        """Careers pages link to the board's login URL; its query is sign-in
        state, not filters."""
        markup = (
            '<a href="https://target.wd5.myworkdayjobs.com/targetcareers/login'
            '?redirect=%2Ftargetcareers%2FuserHome">Sign in</a>'
        )
        match = WorkdayAdapter.match("https://corporate.target.com/careers", markup)
        self.assertEqual(match.params["site"], "targetcareers")
        self.assertEqual(match.params["filters"], {})

    def test_facets_are_read_from_the_url(self):
        m = WorkdayAdapter.match(
            "https://target.wd5.myworkdayjobs.com/targetcareers"
            "?country=India&jobFamilyGroup=Technology&q=engineer"
        )
        self.assertEqual(
            m.params["filters"],
            {"Location_Country": ["India"], "jobFamilyGroup": ["Technology"]},
        )
        self.assertEqual(m.params["searchText"], "engineer")

    def test_labels_are_resolved_to_board_ids(self):
        """Workday wants opaque ids; a registered URL should carry readable labels."""

        class Board(FakeFetcher):
            def post_json(self, url, body, **kwargs):
                self.calls.append(body.get("appliedFacets"))
                if body["limit"] == 1 and not body["appliedFacets"]:
                    return {
                        "facets": [
                            {
                                "facetParameter": "Location_Country",
                                "values": [
                                    {"descriptor": "India", "id": "IN-ID"},
                                    {"descriptor": "Japan", "id": "JP-ID"},
                                ],
                            }
                        ],
                        "total": 0,
                        "jobPostings": [],
                    }
                return {"total": 0, "jobPostings": []}

        url = "https://target.wd5.myworkdayjobs.com/targetcareers?country=India"
        fetcher = Board({})
        adapter = WorkdayAdapter(
            fetcher=fetcher, company="Target", source_url=url,
            params=WorkdayAdapter.match(url).params, options=Options(fetch_details=False),
        )
        list(adapter.fetch_jobs())
        self.assertIn({"Location_Country": ["IN-ID"]}, fetcher.calls)

    def test_unknown_facet_value_is_reported(self):
        class Board(FakeFetcher):
            def post_json(self, url, body, **kwargs):
                return {
                    "facets": [
                        {
                            "facetParameter": "Location_Country",
                            "values": [{"descriptor": "India", "id": "IN-ID"}],
                        }
                    ],
                    "total": 0,
                    "jobPostings": [],
                }

        url = "https://target.wd5.myworkdayjobs.com/targetcareers?country=Atlantis"
        adapter = WorkdayAdapter(
            fetcher=Board({}), company="Target", source_url=url,
            params=WorkdayAdapter.match(url).params, options=Options(fetch_details=False),
        )
        with self.assertLogs("jobscraper.adapters.workday", level="WARNING") as logs:
            list(adapter.fetch_jobs())
        self.assertIn("Atlantis", " ".join(logs.output))

    def test_paginates_until_total(self):
        def payload(total, count, start):
            return {
                "total": total,
                "jobPostings": [
                    {
                        "title": f"Engineer {start + i}",
                        "externalPath": f"/job/Pune/Engineer_{start + i}",
                        "locationsText": "Pune",
                        "bulletFields": [f"JR{start + i}"],
                    }
                    for i in range(count)
                ],
            }

        class Paged(FakeFetcher):
            def post_json(self, url, body, **kwargs):
                self.calls.append(f"offset={body['offset']}")
                offset = body["offset"]
                return payload(45, min(20, max(0, 45 - offset)), offset)

        fetcher = Paged({})
        adapter = WorkdayAdapter(
            fetcher=fetcher,
            company="Acme",
            source_url="https://acme.wd5.myworkdayjobs.com/Careers",
            params={"host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "Careers"},
            options=Options(fetch_details=False),
        )
        jobs = list(adapter.fetch_jobs())
        self.assertEqual(len(jobs), 45)
        self.assertEqual(
            [c for c in fetcher.calls if isinstance(c, str) and c.startswith("offset=")],
            ["offset=0", "offset=20", "offset=40"],
        )
        self.assertEqual(jobs[0].job_id, "JR0")


JPMC_URL = (
    "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/jobs"
    "?lastSelectedFacet=CATEGORIES&location=India&locationId=300000000289360"
    "&locationLevel=country&mode=location"
    "&selectedCategoriesFacet=300000086152753%3B300026872751628"
)


class TestOracleCloud(unittest.TestCase):
    def test_parses_site_lang_and_filters(self):
        match = OracleCloudAdapter.match(JPMC_URL)
        self.assertEqual(match.params["site"], "CX_1001")
        self.assertEqual(match.params["lang"], "en")
        self.assertEqual(
            match.params["filters"],
            {
                "lastSelectedFacet": "CATEGORIES",
                "location": "India",
                "locationId": "300000000289360",
                "selectedCategoriesFacet": "300000086152753;300026872751628",
            },
        )

    def test_ui_only_params_are_dropped(self):
        # `mode` and `locationLevel` make the API reject the whole finder.
        filters = OracleCloudAdapter.match(JPMC_URL).params["filters"]
        self.assertNotIn("mode", filters)
        self.assertNotIn("locationLevel", filters)

    def test_shell_escaped_url_loses_every_filter(self):
        """A URL both backslash-escaped and quoted arrives with literal
        backslashes; unfixed, the whole board gets scraped."""
        from jobscraper.utils import normalise_url

        mangled = (
            r"https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/"
            r"CX_1001/jobs\?location\=India\&locationId\=300000000289360"
        )
        self.assertEqual(OracleCloudAdapter.match(mangled).params["filters"], {})
        fixed = OracleCloudAdapter.match(normalise_url(mangled)).params["filters"]
        self.assertEqual(fixed, {"location": "India", "locationId": "300000000289360"})

    def test_unrecognised_parameter_is_reported(self):
        url = (
            "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/"
            "CX_1001/jobs?someUnknownFacet=India"
        )
        with self.assertLogs("jobscraper.adapters.oraclecloud", level="WARNING") as logs:
            OracleCloudAdapter.match(url)
        joined = " ".join(logs.output)
        self.assertIn("someUnknownFacet", joined)
        self.assertIn("whole board", joined)

    def test_facet_semicolons_are_encoded_in_the_finder(self):
        class Capture(FakeFetcher):
            def get_json(self, url, **kwargs):
                self.calls.append(url)
                return {"items": [{"TotalJobsCount": 0, "requisitionList": []}]}

        fetcher = Capture({})
        adapter = OracleCloudAdapter(
            fetcher=fetcher, company="JPMC", source_url=JPMC_URL,
            params=OracleCloudAdapter.match(JPMC_URL).params, options=Options(),
        )
        list(adapter.fetch_jobs())
        url = fetcher.calls[0]
        # A raw ';' would terminate the finder name and 400 the request.
        self.assertIn("selectedCategoriesFacet=300000086152753%3B300026872751628", url)
        self.assertIn("finder=findReqs;siteNumber=CX_1001", url)

    def test_pagination_and_fields(self):
        listing = {
            "Id": "210753695",
            "Title": "Lead Software Engineer",
            "PostedDate": "2026-08-01",
            "PrimaryLocation": "Mumbai, Maharashtra, India",
            "JobFamily": "Software Engineering",
        }
        detail = {
            "RequisitionId": "210753695",
            "JobSchedule": "Full time",
            "ExternalPostedEndDate": "2026-08-27T04:00:00+00:00",
            "ExternalDescriptionStr": "<p>Build systems.</p>",
            "ExternalQualificationsStr": "<p>5 years of experience.</p>",
        }

        class Paged(FakeFetcher):
            def get_json(self, url, **kwargs):
                self.calls.append(url)
                if "RequisitionDetails" in url:
                    return {"items": [detail]}
                offset = int(url.split("offset=")[1].split(",")[0])
                count = min(100, max(0, 107 - offset))
                return {
                    "items": [
                        {
                            "TotalJobsCount": 107,
                            "requisitionList": [
                                {**listing, "Id": str(offset + i)} for i in range(count)
                            ],
                        }
                    ]
                }

        fetcher = Paged({})
        adapter = OracleCloudAdapter(
            fetcher=fetcher, company="JPMC", source_url=JPMC_URL,
            params=OracleCloudAdapter.match(JPMC_URL).params, options=Options(page_size=100),
        )
        jobs = list(adapter.fetch_jobs())
        self.assertEqual(len(jobs), 107)
        self.assertTrue(any("offset=100" in c for c in fetcher.calls))
        job = jobs[0]
        self.assertEqual(job.location, "Mumbai, Maharashtra, India")
        self.assertEqual(job.employment_type, "Full time")
        self.assertEqual(job.apply_by_date, "2026-08-27")
        self.assertIn("Build systems.", job.description_text)


IBM_URL = (
    "https://www.ibm.com/in-en/careers/search"
    "?field_keyword_08[0]=Software Engineering"
    "&field_keyword_08[1]=Data %26 Analytics"
    "&field_keyword_05[0]=India"
)


class TestIBM(unittest.TestCase):
    def test_indexed_facet_params_are_grouped(self):
        """`field_keyword_08[0]` and `[1]` are one facet with two values."""
        params = IBMAdapter.match(IBM_URL).params
        self.assertEqual(
            params["filters"],
            {
                "field_keyword_08": ["Software Engineering", "Data & Analytics"],
                "field_keyword_05": ["India"],
            },
        )

    def test_non_ibm_url_ignored(self):
        self.assertIsNone(IBMAdapter.match("https://acme.com/careers/search?x=1"))

    def test_non_careers_ibm_url_ignored(self):
        self.assertIsNone(IBMAdapter.match("https://www.ibm.com/products/watsonx"))

    def test_url_without_facets_warns(self):
        with self.assertLogs("jobscraper.adapters.ibm", level="WARNING") as logs:
            IBMAdapter.match("https://www.ibm.com/in-en/careers/search?unknown=1")
        self.assertIn("whole board", " ".join(logs.output))

    def _adapter(self, fetcher, **options):
        return IBMAdapter(
            fetcher=fetcher, company="IBM", source_url=IBM_URL,
            params=IBMAdapter.match(IBM_URL).params, options=Options(**options),
        )

    def test_facets_become_terms_clauses(self):
        """Values of one facet OR together; separate facets AND together."""

        class Capture(FakeFetcher):
            def post_json(self, url, body, **kwargs):
                self.calls.append(body)
                return {"hits": {"total": {"value": 0}, "hits": []}}

        fetcher = Capture({})
        list(self._adapter(fetcher).fetch_jobs())
        must = fetcher.calls[0]["post_filter"]["bool"]["must"]
        self.assertIn({"terms": {"field_keyword_05": ["India"]}}, must)
        self.assertIn(
            {"terms": {"field_keyword_08": ["Software Engineering", "Data & Analytics"]}}, must
        )

    def test_pagination_and_field_mapping(self):
        def hit(index):
            return {
                "_id": f"hash{index}",
                "_source": {
                    "title": f"Data Engineer {index}",
                    "url": f"https://careers.ibm.com/careers/JobDetail?jobId=1101{index:02d}",
                    "description": "teaser...",
                    "body": "Requires 3+ years of experience with Java.",
                    "field_keyword_08": "Software Engineering",
                    "field_keyword_18": "Professional",
                    "field_keyword_19": "Bangalore, IN",
                },
            }

        class Paged(FakeFetcher):
            def post_json(self, url, body, **kwargs):
                self.calls.append(f"from={body['from']} size={body['size']}")
                start = body["from"]
                count = min(body["size"], max(0, 150 - start))
                return {
                    "hits": {"total": {"value": 150}, "hits": [hit(start + i) for i in range(count)]}
                }

        fetcher = Paged({})
        jobs = list(self._adapter(fetcher, page_size=100).fetch_jobs())
        self.assertEqual(len(jobs), 150)
        self.assertEqual(fetcher.calls, ["from=0 size=100", "from=100 size=100"])

        job = jobs[0]
        self.assertEqual(job.job_id, "110100")  # the jobId, not the index hash
        self.assertEqual(job.location, "Bangalore, IN")
        # `body` is the full text; `description` is only a teaser.
        self.assertIn("3+ years", job.description_text)
        self.assertNotIn("teaser", job.description_text)
        job.enrich()
        self.assertEqual(job.city, "Bangalore")
        self.assertEqual(job.max_experience_years, 3.0)

    def test_entry_level_maps_to_a_seniority(self):
        class One(FakeFetcher):
            def post_json(self, url, body, **kwargs):
                return {
                    "hits": {
                        "total": {"value": 1},
                        "hits": [
                            {
                                "_id": "h",
                                "_source": {
                                    "title": "Associate Developer",
                                    "url": "https://careers.ibm.com/careers/JobDetail?jobId=1",
                                    "body": "text",
                                    "field_keyword_18": "Entry Level",
                                    "field_keyword_19": "Pune, IN",
                                },
                            }
                        ],
                    }
                }

        jobs = list(self._adapter(One({})).fetch_jobs())
        self.assertEqual(jobs[0].seniority, "graduate")


class TestSmartRecruiters(unittest.TestCase):
    def test_offset_pagination_and_fields(self):
        class Paged(FakeFetcher):
            def get_json(self, url, **kwargs):
                self.calls.append(url)
                if "/postings/" in url:
                    return {
                        "jobAd": {
                            "sections": {
                                "jobDescription": {"title": "Job", "text": "<p>Do the thing.</p>"}
                            }
                        }
                    }
                offset = int(url.split("offset=")[1])
                count = min(100, max(0, 150 - offset))
                return {
                    "totalFound": 150,
                    "content": [
                        {
                            "id": str(offset + i),
                            "name": f"Analyst {offset + i}",
                            "location": {"city": "Pune", "region": "MH", "country": "in"},
                            "department": {"label": "Finance"},
                            "typeOfEmployment": {"label": "Full-time"},
                            "releasedDate": "2026-01-01T00:00:00Z",
                        }
                        for i in range(count)
                    ],
                }

        fetcher = Paged({})
        adapter = SmartRecruitersAdapter(
            fetcher=fetcher, company="Acme", source_url="https://careers.smartrecruiters.com/Acme",
            params={"org": "Acme"}, options=Options(max_jobs=101),
        )
        jobs = list(adapter.fetch_jobs())
        self.assertEqual(len(jobs), 101)  # crossed the page boundary
        self.assertEqual(jobs[0].location, "Pune, MH, in")
        self.assertEqual(jobs[0].department, "Finance")
        self.assertTrue(any("offset=100" in c for c in fetcher.calls))


class TestWorkable(unittest.TestCase):
    def test_fields(self):
        payload = {
            "jobs": [
                {
                    "title": "QA Engineer",
                    "shortcode": "ABC123",
                    "city": "Pune",
                    "country": "India",
                    "department": "Quality",
                    "employment_type": "Full-time",
                    "published_on": "2026-02-02",
                    "url": "https://apply.workable.com/acme/j/ABC123",
                    "description": "<p>Test things.</p>",
                    "requirements": "<p>3 years.</p>",
                }
            ]
        }
        jobs, _ = run(WorkableAdapter, {"widget/accounts": payload}, {"org": "acme"})
        job = jobs[0]
        self.assertEqual(job.location, "Pune, India")
        self.assertEqual(job.job_id, "ABC123")
        self.assertIn("Test things.", job.description_text)
        self.assertIn("3 years.", job.description_text)


class TestRecruitee(unittest.TestCase):
    def test_fields(self):
        payload = {
            "offers": [
                {
                    "id": 7,
                    "title": "Designer",
                    "careers_url": "https://acme.recruitee.com/o/designer",
                    "location": "Amsterdam",
                    "department": "Design",
                    "employment_type_code": "fulltime",
                    "published_at": "2026-03-03",
                    "description": "<p>Design things.</p>",
                    "requirements": "<p>Portfolio.</p>",
                    "salary": {"min": 60000, "max": 80000, "currency": "EUR", "period": "year"},
                    "status": "published",
                },
                {"id": 8, "title": "Draft role", "status": "draft"},
            ]
        }
        jobs, _ = run(RecruiteeAdapter, {"api/offers": payload}, {"org": "acme"})
        self.assertEqual([j.title for j in jobs], ["Designer"])
        self.assertEqual(jobs[0].salary, "60000 - 80000 EUR / year")


class TestBambooHR(unittest.TestCase):
    def test_fields_and_detail_lookup(self):
        responses = {
            "/careers/list": {
                "result": [
                    {
                        "id": 55,
                        "jobOpeningName": "Recruiter",
                        "departmentLabel": "People",
                        "employmentStatusLabel": "Full-Time",
                        "location": {"city": "Pune", "state": "MH"},
                    }
                ]
            },
            "/careers/55/detail": {"result": {"jobOpening": {"description": "<p>Hire people.</p>"}}},
        }
        jobs, fetcher = run(BambooHRAdapter, responses, {"org": "acme"})
        self.assertEqual(jobs[0].location, "Pune, MH")
        self.assertEqual(jobs[0].description_text, "Hire people.")
        self.assertTrue(any("detail" in c for c in fetcher.calls))

    def test_no_details_skips_detail_requests(self):
        responses = {"/careers/list": {"result": [{"id": 55, "jobOpeningName": "Recruiter"}]}}
        jobs, fetcher = run(BambooHRAdapter, responses, {"org": "acme"}, fetch_details=False)
        self.assertEqual(jobs[0].description_text, "")
        self.assertFalse([c for c in fetcher.calls if "detail" in c])


if __name__ == "__main__":
    unittest.main(verbosity=2)
