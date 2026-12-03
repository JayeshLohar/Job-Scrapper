"""Derive structured fields from the messy text an ATS gives us.

Three jobs:

* `parse_experience`  - "5+ years of experience" -> (5, None)
* `parse_place`       - a 9-part postal address -> just the city
* `parse_seniority`   - the level named in the title
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .utils import clean_text

# --------------------------------------------------------------- experience

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
}
_WORD_NUMBER_RE = re.compile(
    r"\b(" + "|".join(WORD_NUMBERS) + r")\s+(?=(?:\+\s*)?(?:years?|yrs?)\b)", re.I
)

# "3-5 years", "3 to 5 years"
_RANGE = re.compile(
    r"(?<![\d.])(\d{1,2})\s*(?:\+|plus)?\s*(?:[-–—]|to|through)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b",
    re.I,
)
# "5+ years", "5 plus years"
_MINIMUM = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:\+|plus)\s*(?:years?|yrs?)\b", re.I)
# "at least 5 years", "minimum of 5 years", "more than 5 years"
_AT_LEAST = re.compile(
    r"\b(?:minimum|min\.?|at\s+least|atleast|over|more\s+than|no\s+less\s+than|"
    r"upwards\s+of)\s+(?:of\s+)?(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b",
    re.I,
)
# bare "5 years"
_PLAIN = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:years?|yrs?)\b", re.I)

# A number of years only counts if it is talking about the candidate.
_EXPERIENCE_CONTEXT = re.compile(
    r"experien|exp\.|background|hands[\s-]?on|track\s+record|working\s+(?:with|in|as)|"
    r"professional|industry|relevant|practical|proven|expertise|worked",
    re.I,
)
# ... and not about the company or the calendar.
_NEGATIVE_CONTEXT = re.compile(
    r"years?\s+ago|past\s+\d|last\s+\d{1,2}\s+years|over\s+the\s+years|founded|"
    r"for\s+over\s+\d{1,3}\s+years,|history|anniversar|serving\s+clients|"
    r"visa|tenure|vacation|notice\s+period",
    re.I,
)
# A "preferred" requirement is softer than a hard one, so it loses ties.
_SOFT_REQUIREMENT = re.compile(
    r"prefer|nice\s+to\s+have|a\s+plus|bonus|desirable|ideally|advantage|"
    r"would\s+be\s+great|good\s+to\s+have",
    re.I,
)

MAX_PLAUSIBLE_YEARS = 40
CONTEXT_WINDOW = 90


class Experience(NamedTuple):
    minimum: float | None
    maximum: float | None
    evidence: str

    @property
    def known(self) -> bool:
        return self.minimum is not None

    @property
    def years(self) -> float | None:
        """The single number worth storing: the top of a stated range
        ("3-5 years" -> 5), or the figure itself when open-ended ("5+" -> 5)."""
        return self.maximum if self.maximum is not None else self.minimum


def _normalise_word_numbers(text: str) -> str:
    return _WORD_NUMBER_RE.sub(lambda m: f"{WORD_NUMBERS[m.group(1).lower()]} ", text)


_SENTENCE_BREAK = re.compile(r"[.;!?\n•,]|\s-\s|\bbut\b|\bhowever\b")


def _sentence_around(text: str, start: int, end: int) -> str:
    """The clause containing a match.

    "5+ years required. 10 years preferred." must not let "preferred" bleed
    onto the first requirement, so soft/negative markers are judged per clause
    rather than over a fixed character window.
    """
    left = 0
    for break_match in _SENTENCE_BREAK.finditer(text, 0, start):
        left = break_match.end()
    right_match = _SENTENCE_BREAK.search(text, end)
    right = right_match.start() if right_match else len(text)
    return text[left:right]


def _candidates(text: str) -> list[tuple[float, float | None, str, bool]]:
    """Every "N years" mention that plausibly states a requirement.

    Returns (low, high, evidence, is_hard_requirement).
    """
    found: list[tuple[float, float | None, str, bool]] = []
    claimed: list[tuple[int, int]] = []

    def overlaps(span: tuple[int, int]) -> bool:
        return any(span[0] < end and start < span[1] for start, end in claimed)

    # Most specific pattern first so "3-5 years" is not also read as "5 years".
    for pattern, kind in (
        (_RANGE, "range"),
        (_AT_LEAST, "at_least"),
        (_MINIMUM, "minimum"),
        (_PLAIN, "plain"),
    ):
        for match in pattern.finditer(text):
            if overlaps(match.span()):
                continue
            # Positive signal may sit a sentence away ("Qualifications: ... 5 years").
            window = text[
                max(0, match.start() - CONTEXT_WINDOW) : match.end() + CONTEXT_WINDOW
            ]
            # Hedges and false positives are judged only within the clause.
            clause = _sentence_around(text, match.start(), match.end())
            if _NEGATIVE_CONTEXT.search(clause) or not _EXPERIENCE_CONTEXT.search(window):
                continue

            low = float(match.group(1))
            high = float(match.group(2)) if kind == "range" else None
            if low > MAX_PLAUSIBLE_YEARS or (high and high > MAX_PLAUSIBLE_YEARS):
                continue
            if high is not None and high < low:
                low, high = high, low

            claimed.append(match.span())
            found.append(
                (low, high, clean_text(match.group(0)), not _SOFT_REQUIREMENT.search(clause))
            )
    return found


def parse_experience(*texts: str) -> Experience:
    """Extract the entry bar in years from a job description.

    When a posting states several requirements ("2+ years with Python, 5+ years
    overall") the *highest* hard minimum is the real bar, so that is what we
    return. Requirements hedged as "preferred" only count if nothing else does.
    """
    blob = _normalise_word_numbers(clean_text(" ".join(t for t in texts if t)))
    if not blob:
        return Experience(None, None, "")

    candidates = _candidates(blob)
    if not candidates:
        return Experience(None, None, "")

    hard = [c for c in candidates if c[3]]
    pool = hard or candidates
    low, high, evidence, _ = max(pool, key=lambda c: c[0])
    return Experience(low, high, evidence)


# ----------------------------------------------------------------- location

_COUNTRY_NAMES = {
    "india", "united states", "united states of america", "usa", "us", "u.s.",
    "u.s.a.", "united kingdom", "uk", "england", "scotland", "wales", "ireland",
    "canada", "australia", "new zealand", "singapore", "malaysia", "japan",
    "china", "hong kong", "taiwan", "south korea", "korea", "philippines",
    "indonesia", "thailand", "vietnam", "germany", "france", "spain", "italy",
    "netherlands", "belgium", "switzerland", "austria", "sweden", "norway",
    "denmark", "finland", "poland", "portugal", "romania", "czech republic",
    "czechia", "hungary", "greece", "turkey", "israel", "united arab emirates",
    "uae", "saudi arabia", "qatar", "egypt", "south africa", "nigeria", "kenya",
    "brazil", "mexico", "argentina", "chile", "colombia", "peru", "costa rica",
    "russia", "ukraine", "luxembourg", "iceland", "estonia", "lithuania",
    "latvia", "bulgaria", "croatia", "slovakia", "slovenia", "serbia",
}

_INDIAN_STATES = {
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh",
    "goa", "gujarat", "haryana", "himachal pradesh", "jharkhand", "karnataka",
    "kerala", "madhya pradesh", "maharashtra", "manipur", "meghalaya", "mizoram",
    "nagaland", "odisha", "orissa", "punjab", "rajasthan", "sikkim", "tamil nadu",
    "telangana", "tripura", "uttar pradesh", "uttarakhand", "west bengal",
    "delhi", "new delhi", "jammu and kashmir", "ladakh", "puducherry",
    "chandigarh", "andaman and nicobar islands", "dadra and nagar haveli",
    "daman and diu", "lakshadweep",
}

_US_STATES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
    "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina",
    "south dakota", "tennessee", "texas", "utah", "vermont", "virginia",
    "washington", "west virginia", "wisconsin", "wyoming", "district of columbia",
}

_REGION_NAMES = _INDIAN_STATES | _US_STATES | {
    "ontario", "quebec", "british columbia", "alberta", "nova scotia",
    "new south wales", "victoria", "queensland", "western australia",
    "bavaria", "bayern", "catalonia", "cataluna", "lombardy", "ile-de-france",
}

# "NY", "CA", "IN-KA", "GB-ENG"
_REGION_CODE = re.compile(r"^[A-Z]{2}(?:[-_][A-Z0-9]{2,3})?$")
# "560103", "94105", "SW1A 1AA", "M5V 3A8"
_POSTCODE = re.compile(r"^\d{4,6}$|^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$|^\d{5}-\d{4}$", re.I)

#: A postcode stuck onto the end of a city name, with no separating comma.
_TRAILING_POSTCODE = re.compile(
    r"[\s,-]+(?:\d{4,6}|[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})$", re.I
)
_REMOTE_ONLY = re.compile(r"^\s*(?:fully\s+)?(?:remote|work\s+from\s+home|wfh|anywhere)\b", re.I)
_LOCATION_SPLIT = re.compile(r"\s*[|;]\s*|\s+/\s+")

# ISO-3166 alpha-2 codes that show up as the final token of an address. Several
# collide with US state codes ("IN", "CA", "DE", "OK"), so these are only read
# as countries in the trailing position, where a country is what they mean.
_COUNTRY_CODES = {
    "in", "us", "gb", "ca", "au", "nz", "sg", "my", "jp", "cn", "hk", "tw",
    "kr", "ph", "id", "th", "vn", "de", "fr", "es", "it", "nl", "be", "ch",
    "at", "se", "no", "dk", "fi", "pl", "pt", "ro", "cz", "hu", "gr", "tr",
    "il", "ae", "sa", "qa", "eg", "za", "ng", "ke", "br", "mx", "ar", "cl",
    "co", "pe", "cr", "ru", "ua", "ie", "lu", "is", "ee", "lt", "lv", "bg",
    "hr", "sk", "si", "rs",
}


class Place(NamedTuple):
    city: str
    region: str
    country: str


def _is_country(token: str, trailing: bool = False) -> bool:
    text = token.lower().strip(". ")
    if text in _COUNTRY_NAMES:
        return True
    return trailing and len(text) == 2 and text in _COUNTRY_CODES


def _is_region(token: str) -> bool:
    return token.lower() in _REGION_NAMES or bool(_REGION_CODE.match(token.strip()))


def _is_postcode(token: str) -> bool:
    return bool(_POSTCODE.match(token.strip()))


def parse_place(raw: str) -> Place:
    """Reduce a free-form location string to (city, region, country).

    Handles the long-form addresses Oracle and Workday emit, e.g.
    "Parcel 9, Embassy Tech Village, ..., Bengaluru, IN-KA, 560103, IN"
    -> Place(city="Bengaluru", region="IN-KA", country="IN").
    """
    text = clean_text(raw)
    if not text:
        return Place("", "", "")

    # "Remote (United States)" / "Remote - India"
    if _REMOTE_ONLY.match(text):
        trailing = re.split(r"[-–—(),]", text, maxsplit=1)
        country = clean_text(trailing[1]).strip(") ") if len(trailing) > 1 else ""
        return Place("Remote", "", country if _is_country(country) else "")

    tokens = [clean_text(t) for t in text.split(",")]
    tokens = [t for t in tokens if t]
    if not tokens:
        return Place("", "", "")

    region = country = ""
    # Peel the administrative tail: postcode / region / country, in any order.
    # Only the very last token may be a bare country code.
    trailing = True
    while len(tokens) > 1:
        last = tokens[-1]
        if _is_country(last, trailing=trailing):
            country = country or last
        elif _is_postcode(last):
            pass  # postcodes are never worth keeping
        elif _is_region(last):
            region = region or last
        else:
            break
        tokens.pop()
        trailing = False

    city = tokens[-1] if tokens else ""
    # Workday and other boards send a whole street address with no comma before
    # the postcode: "... Outer Ring Rd, Bangalore 540065".
    city = _TRAILING_POSTCODE.sub("", city).strip()

    # A single "Bengaluru"-style token that is really a country/region.
    if len(tokens) == 1 and (_is_country(city) or _is_region(city)):
        if _is_country(city):
            country, city = country or city, ""
        else:
            region, city = region or city, ""

    # Fill blanks from the discarded leading tokens ("US, CA, Santa Clara").
    for token in tokens[:-1]:
        if not country and _is_country(token):
            country = token
        elif not region and _is_region(token):
            region = token

    return Place(city, region, country)


def parse_locations(raw: str) -> list[Place]:
    """A posting can list several offices - "Pune | Bengaluru"."""
    return [parse_place(part) for part in _LOCATION_SPLIT.split(clean_text(raw)) if part.strip()]


# ---------------------------------------------------------------- seniority

# Ordered: the first match wins, so specific titles precede generic ones.
_SENIORITY = (
    ("intern", re.compile(r"\b(intern|internship|trainee|apprentice)\b", re.I)),
    ("graduate", re.compile(r"\b(graduate|campus|fresher|entry[\s-]level|new\s+grad)\b", re.I)),
    ("vp", re.compile(r"\b(vice\s+president|vp|svp|evp)\b", re.I)),
    ("director", re.compile(r"\b(director|head\s+of)\b", re.I)),
    # "manager" only. "management" is a *domain* far more often than a level -
    # "Wealth Management", "Enterprise Content Management", "Program Management"
    # are all individual-contributor roles.
    ("manager", re.compile(r"\bmanagers?\b", re.I)),
    ("principal", re.compile(r"\b(principal|distinguished|fellow)\b", re.I)),
    # Architect is a track of its own, not a synonym for principal - an
    # "Application Architect" is not necessarily above a senior engineer.
    ("architect", re.compile(r"\barchitect\b", re.I)),
    ("staff", re.compile(r"\bstaff\b", re.I)),
    ("lead", re.compile(r"\b(lead|leader)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|iii|iv)\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr\.?|associate|assistant)\b", re.I)),
)

#: Every level `parse_seniority` can return, for validation and CLI help.
SENIORITY_LEVELS = tuple(label for label, _ in _SENIORITY)


def parse_seniority(title: str) -> str:
    text = clean_text(title)
    for label, pattern in _SENIORITY:
        if pattern.search(text):
            return label
    return ""
