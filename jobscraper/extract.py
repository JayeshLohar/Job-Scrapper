"""Extract a Job from an arbitrary job-detail page.

Order of preference:
1. schema.org JobPosting JSON-LD  (most ATS and CMS templates emit it)
2. Open Graph / meta tags
3. DOM heuristics (h1, elements whose class/id mentions location/department/...)
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

from bs4 import BeautifulSoup

from .models import Job
from .utils import absolute, clean_text, first, format_salary, html_to_text

# Independent signals that a page is one job posting rather than a careers
# landing/culture page. Culture pages often say "apply now" too, so a single
# signal is not enough - see `looks_like_job_page`.
JOB_PAGE_SIGNALS = (
    re.compile(r"\b(apply now|apply for this job|apply to this|submit (your )?application)\b", re.I),
    re.compile(r"\b(job description|about the role|role overview|position summary|the opportunity)\b", re.I),
    re.compile(r"\b(responsibilities|what you.ll do|what you will do|in this role|day to day)\b", re.I),
    re.compile(r"\b(qualifications|requirements|what we.re looking for|who you are|"
               r"minimum requirements|preferred qualifications|your experience)\b", re.I),
    re.compile(r"\b(full[- ]time|part[- ]time|contract|internship|employment type|"
               r"job type|req(uisition)? id|job id)\b", re.I),
)


def iter_jsonld(soup: BeautifulSoup) -> Iterator[dict[str, Any]]:
    """Yield every JSON-LD object on the page, flattening @graph and lists."""
    for tag in soup.find_all("script", type=lambda t: t and "ld+json" in t):
        payload = tag.string or tag.get_text() or ""
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                yield node
                if isinstance(node.get("@graph"), (list, dict)):
                    stack.append(node["@graph"])


def find_job_posting_ld(soup: BeautifulSoup) -> dict[str, Any] | None:
    for node in iter_jsonld(soup):
        types = node.get("@type") or node.get("type") or ""
        types = types if isinstance(types, list) else [types]
        if any(str(t).lower() == "jobposting" for t in types):
            return node
    return None


def _ld_location(node: dict[str, Any]) -> str:
    places = node.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    out: list[str] = []
    for place in places:
        if isinstance(place, str):
            out.append(clean_text(place))
            continue
        if not isinstance(place, dict):
            continue
        address = place.get("address")
        if isinstance(address, str):
            out.append(clean_text(address))
        elif isinstance(address, dict):
            bits = [
                address.get("addressLocality"),
                address.get("addressRegion"),
                address.get("addressCountry"),
            ]
            bits = [clean_text(b.get("name") if isinstance(b, dict) else b) for b in bits]
            joined = ", ".join(b for b in bits if b)
            if joined:
                out.append(joined)
        elif place.get("name"):
            out.append(clean_text(place["name"]))

    if node.get("jobLocationType") == "TELECOMMUTE" or not out:
        remote_area = node.get("applicantLocationRequirements")
        remote_area = remote_area if isinstance(remote_area, list) else [remote_area or {}]
        names = [clean_text(a.get("name")) for a in remote_area if isinstance(a, dict)]
        names = [n for n in names if n]
        if node.get("jobLocationType") == "TELECOMMUTE":
            label = "Remote" + (f" ({', '.join(names)})" if names else "")
            out.insert(0, label)
    seen: list[str] = []
    for item in out:
        if item and item not in seen:
            seen.append(item)
    return " | ".join(seen)


def _ld_salary(node: dict[str, Any]) -> str:
    salary = node.get("baseSalary") or node.get("estimatedSalary")
    if isinstance(salary, list):
        salary = salary[0] if salary else None
    if not isinstance(salary, dict):
        return clean_text(salary) if salary else ""
    value = salary.get("value")
    currency = salary.get("currency") or salary.get("currencyCode") or ""
    if isinstance(value, dict):
        return format_salary(
            value.get("minValue") or value.get("value"),
            value.get("maxValue"),
            currency,
            value.get("unitText"),
        )
    return format_salary(value, None, currency, None)


def job_from_jsonld(node: dict[str, Any], page_url: str) -> Job:
    employment = node.get("employmentType")
    if isinstance(employment, list):
        employment = ", ".join(clean_text(e) for e in employment if e)

    org = node.get("hiringOrganization") or {}
    company = org.get("name") if isinstance(org, dict) else org

    description_html = node.get("description") or ""
    return Job(
        company=clean_text(company),
        title=first(node.get("title"), node.get("name")),
        url=first(node.get("url"), page_url) or page_url,
        job_id=first(node.get("identifier", {}).get("value")
                     if isinstance(node.get("identifier"), dict)
                     else node.get("identifier")),
        location=_ld_location(node),
        department=first(node.get("occupationalCategory"), node.get("industry")),
        employment_type=clean_text(employment),
        salary=_ld_salary(node),
        posted_at=first(node.get("datePosted")),
        description_html=description_html,
        description_text=html_to_text(description_html),
        apply_url=first(node.get("url"), page_url),
        source="jsonld",
    )


# --------------------------------------------------------------- heuristics

# (class-name pattern, exact-label pattern) per field. Class names are checked
# first because they are far less likely to match prose than a label lookup.
_LABELS = {
    "location": (
        re.compile(r"location|office|workplace|geo", re.I),
        re.compile(r"^(job\s+)?(location|office|city|workplace)s?\b", re.I),
    ),
    "department": (
        re.compile(r"department|team|category|function|discipline", re.I),
        re.compile(r"^(department|team|category|function|discipline)s?\b", re.I),
    ),
    "employment_type": (
        re.compile(r"employment|job-?type|contract|commitment|schedule", re.I),
        re.compile(r"^(employment(\s+type)?|job\s+type|contract(\s+type)?|commitment|schedule)\b", re.I),
    ),
    "salary": (
        re.compile(r"salary|compensation|pay-?range|remuneration", re.I),
        re.compile(r"^(salary|compensation|pay(\s+range)?|remuneration)\b", re.I),
    ),
}
_CHROME = re.compile(r"filter|nav|menu|search|select|footer|header|dropdown|facet", re.I)
_MAX_FIELD_LEN = 120


def _heuristic_field(soup: BeautifulSoup, patterns: tuple[re.Pattern[str], re.Pattern[str]]) -> str:
    """Read a metadata field from class-name conventions, then `<dt>/<dd>` pairs."""
    class_pattern, label_pattern = patterns

    for element in soup.find_all(attrs={"class": True}):
        classes = " ".join(element.get("class", []))
        if not class_pattern.search(classes) or _CHROME.search(classes):
            continue
        value = clean_text(element.get_text())
        # A real metadata chip is short and is not a sentence.
        if value and len(value) <= _MAX_FIELD_LEN and not value.endswith("."):
            return value

    for term in soup.find_all(["dt", "th", "strong", "b", "span", "label"]):
        label = clean_text(term.get_text()).rstrip(":")
        if not label or len(label) > 30 or not label_pattern.match(label):
            continue
        sibling = term.find_next_sibling()
        if sibling:
            value = clean_text(sibling.get_text())
            if value and value.lower() != label.lower() and len(value) <= _MAX_FIELD_LEN:
                return value
    return ""


# Most specific first: a dedicated description block beats <main>, which on many
# boards also contains the site nav ("Back to jobs", cookie banners, ...).
_DESCRIPTION_SELECTORS = (
    "[class*=job-description], [id*=job-description], [class*=job__description]",
    "[class*=description], [id*=description]",
    "[class*=job-content], [class*=posting], [class*=job-post], [class*=job-body]",
    "article, main, [role=main]",
)


def _description_html(soup: BeautifulSoup) -> str:
    for selector in _DESCRIPTION_SELECTORS:
        best, best_len = "", 0
        for node in soup.select(selector):
            text_len = len(clean_text(node.get_text()))
            if text_len > best_len:
                best, best_len = str(node), text_len
        if best_len > 200:
            return best
    return ""


def job_from_html(markup: str, page_url: str) -> Job:
    soup = BeautifulSoup(markup, "lxml")

    node = find_job_posting_ld(soup)
    if node:
        job = job_from_jsonld(node, page_url)
        if job.is_usable():
            # JSON-LD rarely carries department and often omits salary, so fill
            # the gaps from the DOM rather than leaving them for the (much less
            # reliable) listing-row fallback.
            for name, patterns in _LABELS.items():
                if not getattr(job, name):
                    setattr(job, name, _heuristic_field(soup, patterns))
            if not job.description_html:
                job.description_html = _description_html(soup)
                job.description_text = html_to_text(job.description_html)
            return job

    heading = soup.find("h1")
    og_title = soup.find("meta", property="og:title")
    title = first(
        # Separator matters: an <h1> wrapping several spans would otherwise
        # collapse into "CompatibilityWorking at ...".
        heading.get_text(" ", strip=True) if heading else "",
        og_title.get("content") if og_title else "",
        soup.title.get_text() if soup.title else "",
    )
    # "Senior Engineer - Acme Careers" -> "Senior Engineer"
    title = re.split(r"\s+[|–—]\s+", title)[0].strip()

    description_html = _description_html(soup)
    location = _heuristic_field(soup, _LABELS["location"])
    apply_link = soup.find("a", string=re.compile(r"apply", re.I)) or soup.find(
        "a", attrs={"class": re.compile(r"apply", re.I)}
    )

    return Job(
        title=title,
        url=page_url,
        location=location,
        department=_heuristic_field(soup, _LABELS["department"]),
        employment_type=_heuristic_field(soup, _LABELS["employment_type"]),
        salary=_heuristic_field(soup, _LABELS["salary"]),
        description_html=description_html,
        description_text=html_to_text(description_html),
        apply_url=absolute(page_url, apply_link.get("href")) if apply_link else "",
        source="html",
    )


def looks_like_job_page(markup: str, min_signals: int = 3) -> bool:
    """Filter out careers landing pages, culture pages and category indexes."""
    soup = BeautifulSoup(markup, "lxml")
    if find_job_posting_ld(soup):
        return True
    text = clean_text(soup.get_text(" "))[:20000]
    hits = sum(1 for signal in JOB_PAGE_SIGNALS if signal.search(text))
    return hits >= min_signals
