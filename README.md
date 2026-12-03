# jobscraper

Scrape job postings from company career pages into MySQL. Register a company
under a short name, then scrape it: the tool works out how the board is built,
walks **every page**, opens each posting, pulls out structured fields (title,
location, dates, years of experience) and stores them. Nothing is filtered out
and nothing is judged — it collects.

## Why it is built this way

Most company career pages are not hand-rolled — they are hosted by one of a
handful of applicant tracking systems (ATS), each of which exposes a JSON API.
So the scraper does this:

1. **Detect the ATS** from the URL, and if that is inconclusive, from the landing
   page HTML (a company's own `/careers` page usually just embeds a board).
2. **If it is a known ATS**, call its API. Complete data, exact pagination, no
   HTML parsing, no guessing.
3. **Otherwise**, fall back to the generic HTML crawler: find job links, follow
   the pager, open each posting, extract fields.

Supported: Greenhouse, Lever, Ashby, Workday, Oracle Recruiting Cloud, IBM,
SmartRecruiters, Workable, Recruitee, BambooHR — plus the generic crawler.

Self-hosted careers pages need no adapter at all; the generic crawler handles
them. Adapters exist for hosted platforms, where either the HTML is an empty JS
shell (Workday sends 6.7 KB) or the API collapses 500 requests into one.

## Install

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
source .venv/bin/activate      # so plain `python3` is the venv's interpreter

# Optional, for boards whose jobs are only in JavaScript:
pip install playwright && playwright install chromium
```

### MySQL

```bash
brew install mysql
brew services start mysql          # starts now and on login; 127.0.0.1:3306

mysql -u root -e "
  CREATE DATABASE jobscraper CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
  CREATE USER 'jobscraper'@'127.0.0.1' IDENTIFIED BY 'pick-a-password';
  GRANT ALL PRIVILEGES ON jobscraper.* TO 'jobscraper'@'127.0.0.1';"
```

Put the connection string in `.env` (gitignored — it holds a password):

```
JOBSCRAPER_DB_URL=mysql+pymysql://jobscraper:pick-a-password@127.0.0.1:3306/jobscraper?charset=utf8mb4
```

Everything picks that up automatically. Tables are created on first use, and new
columns are added as the schema grows — which needs an account with `ALTER`, so
grant the app account `ALL PRIVILEGES` on its own database as above. The database
is the only place results are written; there are no output files to keep in sync.

## The two commands

```bash
# 1. Register a company: full name, the short form you will type, the board URL.
python3 -m jobscraper add --name "JPMorgan Chase" --short jpmc \
  --url 'https://jpmc.fa.oraclecloud.com/...'

# 2. Scrape every job on that board. --company takes the short form or the id.
python3 -m jobscraper scrape --company jpmc
python3 -m jobscraper scrape --company 1

#    ...or just one posting, by its own URL.
python3 -m jobscraper scrape --company jpmc \
  --url 'https://jpmc.fa.oraclecloud.com/.../job/210753695'
```

`remove` is the third and last command:

```bash
python3 -m jobscraper remove --company jpmc    # deletes the company and all its jobs
```

`--company` accepts the id, the short form or the full name, so
`--company 1`, `--company jpmc` and `--company "JPMorgan Chase"` are the same
board. The id is printed by `add` and is `companies.id` in the database.

> **Quote the URL, and do not also backslash-escape it.** Quotes and backslashes
> are alternatives, not partners — inside `'...'` a backslash is a literal
> character, so `'...jobs\?location\=India'` puts real backslashes in the URL and
> every filter is silently dropped, scraping the whole board. URLs are
> de-escaped on the way in, but quoting alone is what you want.

`add` checks the URL before storing it, and reports what it will do:

```
adapter : generic
verdict : 19 job links in the page HTML - plain crawling works
```

If the page has no job links in its HTML, `add` tries a headless browser and, if
that reveals the jobs, records the board as needing one — `scrape` then uses it
automatically. If even rendering finds nothing, the board fetches its results
from an API and needs a small adapter.

Got the URL wrong? Just `add` again with the same short name: the board is
replaced in place, so the wrong one is never left behind still being scraped.

## What is stored

```
companies ──► sources            what to scrape
    │
    └──► jobs                    the posting itself
         job_descriptions        the long text, off the hot table
         job_locations ──► locations
         scrape_runs             one row per run
```

**`companies`** the employer, its `short_name` and website · **`sources`** the
careers board (separate because the URL is where the board's filters live) ·
**`locations`** deduplicated places, unique on `(city, region, country)`.

**`jobs`** — `external_id` (the board's requisition id, and the dedupe key; a URL
hash stands in when a board has none), `title`, `seniority`,
`max_experience_years`, `department`, `employment_type`, `primary_location_id`,
`posted_date`, `apply_by_date`, `url`, `content_hash` (reposts of the same role
share it), `lifecycle_status`, `scraped_at`.

`max_experience_years` is the number of years the posting asks for: the top of a
stated range (`3-5 years` → 5) or the figure itself when it is open-ended
(`5+ years` → 5). Parsing handles `at least 6 years` and `two years`; when
several are stated the **highest hard requirement** wins, `"preferred"` loses to
required (judged per clause, so `"5+ required. 10 preferred."` reads as 5), and
boilerplate like `"founded 200 years ago"` is ignored. A posting that states
nothing gets NULL.

**Views:** `open_jobs`, `expired_jobs`, `job_details` — ordinary views over
indexed tables (MySQL has no materialised views), so they are never stale and
query like tables in TablePlus.

### Lifecycle

`expired` = the apply-by date passed. `closed` = the board stopped listing it. A
posting that reappears goes back to `open`. Both run at the end of every scrape;
delisting is only applied after a *complete* pass, so a run cut short by the page
cap proves nothing about what it never reached.

### Not scraping the same job twice

Before a run the stored job keys are loaded, and adapters check that set *before*
requesting a posting's detail page — a repeat run costs one listing request
rather than hundreds. To re-collect a company from scratch, delete its postings
and scrape again:

```sql
DELETE FROM jobs WHERE company_id = 1;
```

## Upgrading an existing database

The earlier version stored screening verdicts, skills, scores, resumes and
application tracking. Those tables are gone. Run [`migrate.sql`](migrate.sql) as
a MySQL administrator to add the new columns; it leaves the retired tables in
place, with the `DROP` statements commented out at the bottom for when you have
checked you want nothing from them (`job_tracking` holds application notes that
nothing else does).

```bash
mysql -u root -p jobscraper < migrate.sql
```

Postings stored before the upgrade keep whatever `migrate.sql` carried over into
`max_experience_years`; a fresh scrape of a re-added company fills in the rest.

## Connecting with TablePlus

MySQL connection: host `127.0.0.1`, port `3306`, user and database `jobscraper`,
password from `.env`.

```sql
SELECT title, city, max_experience_years, posted_date, url
FROM open_jobs ORDER BY posted_date DESC;

SELECT company, COUNT(*) FROM open_jobs GROUP BY company;

SELECT j.title FROM jobs j JOIN job_descriptions d ON d.job_id = j.id
WHERE MATCH(d.description) AGAINST('kafka microservices' IN NATURAL LANGUAGE MODE);
```

## Pagination

**ATS adapters** use each vendor's real paging contract and stop on the reported
total: Greenhouse and Ashby need one request; Lever uses `skip`/`limit`; Workday
`POST`s an `offset` 20 rows at a time; Oracle and IBM page 100–200 at a time.

**The generic adapter** never rewrites the URL — it appends or increments, so
filters survive. It tries `rel=next`, a *Next* anchor, numbered pagers, a
`/page/N` path segment, then a `page`/`p`/`offset` parameter, locking onto
whichever works. The last two are guesses, suppressed when the page renders a
**disabled** Next. Three guards stop every crawl: no unseen job links, never
revisiting a URL, and the board's stored page cap.

For boards with no pager — "Load more" or infinite scroll — the headless browser
recorded by `add` drives the page.

## Being a good citizen

One request per second per host, with retry/backoff on 429 and 5xx. `robots.txt`
is respected for HTML crawling, including `Crawl-delay`. The ATS adapters call
each vendor's public job-board API directly. Check the target's terms before
scraping at scale.

## Tests

```bash
python3 -m unittest discover -s tests
```

149 tests, no external network. The database suite runs against a
`jobscraper_test` MySQL database, so a test run never touches scraped data — it
needs an account that may `CREATE DATABASE`, and skips when there is none, as do
the browser cases without Playwright.
