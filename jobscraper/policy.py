"""Is this posting worth applying to?

Two checks, and a posting can fail either:

* the years it asks for, when it states a number;
* the level in its title, which catches senior roles that state no number.

Rejected postings are still stored, flagged rather than dropped. Retune by
editing the two constants below.
"""

from __future__ import annotations

import re

#: A posting needing this many years or more is rejected. A cutoff, not a
#: maximum: at 4, "4+ years" is rejected and "3+ years" is kept.
REJECT_FROM_YEARS = 4.0

#: Titles too senior to be worth applying to. `\b` matters: it keeps "manager"
#: from matching "Wealth Management", which is a business area, not a level.
REJECT_TITLE = re.compile(
    r"\b(lead|leader|staff|principal|distinguished|fellow|manager|"
    r"director|head\s+of|vice\s+president|vp|svp|evp)\b",
    re.I,
)


def judge(title: str, years: float | None) -> str:
    """Why this posting is not worth applying to, or "" to keep it.

    Postings that state no requirement are kept: plenty of boards never print a
    number, and dropping them would lose real jobs.
    """
    # Experience first: a stated number is the most specific thing we can say.
    if years is not None and float(years) >= REJECT_FROM_YEARS:
        return f"needs {float(years):g} years of experience"

    found = REJECT_TITLE.search(title or "")
    if found:
        return f"title says {found.group(0).lower()!r}"

    return ""
