"""Command line interface.

    python -m jobscraper add --name "JPMorgan Chase" --short jpmc --url "https://jpmc.../jobs"
    python -m jobscraper scrape --company jpmc
    python -m jobscraper scrape --company 1 --url "https://jpmc.../job/210753695"
    python -m jobscraper remove --company jpmc
"""

from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy.exc import OperationalError

from . import db
from .adapters import detect
from .http import Fetcher
from .runner import CompanyConfig, ScrapeResult, derive_website, scrape_company, scrape_one_job
from .utils import normalise_url

log = logging.getLogger("jobscraper")

#: Below this many job links, a "listing" page is really a JS shell.
MIN_CREDIBLE_LINKS = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jobscraper",
        description="Scrape job postings from company career pages.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="register a company and its careers board")
    add.add_argument("--name", required=True, help='the company name, e.g. "JPMorgan Chase"')
    add.add_argument(
        "--short", required=True, help="the short form you will type later, e.g. jpmc"
    )
    add.add_argument("--url", required=True, help="the careers page URL (quote it)")
    add.add_argument("-v", "--verbose", action="store_true")

    scrape = sub.add_parser("scrape", help="scrape a registered company")
    scrape.add_argument(
        "--company", required=True, metavar="ID|SHORT",
        help="the company's id or short form, e.g. 1 or jpmc",
    )
    scrape.add_argument(
        "--url",
        help="scrape only this one job page, instead of the whole board",
    )
    scrape.add_argument("-v", "--verbose", action="store_true")

    remove = sub.add_parser("remove", help="delete a company and all its jobs")
    remove.add_argument(
        "--company", required=True, metavar="ID|SHORT",
        help="the company's id or short form, e.g. 1 or jpmc",
    )
    remove.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    remove.add_argument("-v", "--verbose", action="store_true")

    return parser


# ---------------------------------------------------------------- helpers


def assess_url(url: str, fetcher: Fetcher) -> dict:
    """Work out how this board has to be crawled, before anything is stored.

    A careers page that serves no job links in its HTML would silently scrape
    nothing, so we find out now - and turn the browser on for it - rather than
    after an empty run.
    """
    from bs4 import BeautifulSoup

    from .adapters.generic import GenericAdapter

    report: dict = {"adapter": "", "render": False, "verdict": ""}
    adapter_cls, match, markup = detect(url, fetcher)
    report["adapter"] = adapter_cls.name
    report["filters"] = match.params.get("filters")

    if adapter_cls is not GenericAdapter:
        report["verdict"] = f"handled by the {adapter_cls.name} adapter"
        return report

    if markup is None:
        markup = fetcher.get_text(url)

    probe = GenericAdapter(fetcher=fetcher, company="probe", source_url=url)
    links = probe._candidate_links(BeautifulSoup(markup, "lxml"), url)

    # A real listing page has many job links. One or two are almost always
    # navigation noise on a page whose results are loaded by JavaScript.
    if len(links) >= MIN_CREDIBLE_LINKS:
        report["verdict"] = f"{len(links)} job links in the page HTML - plain crawling works"
        return report

    try:
        from .browser import BrowserRenderer

        with BrowserRenderer(wait_ms=2500) as renderer:
            rendered = renderer.render(url)
        found = probe._candidate_links(BeautifulSoup(rendered, "lxml"), url)
    except Exception as exc:
        report["verdict"] = (
            f"only {len(links)} job link(s) in the page HTML, and the browser "
            f"check could not run ({exc})"
        )
        return report

    report["render"] = len(found) >= MIN_CREDIBLE_LINKS
    report["verdict"] = (
        f"needs a browser - {len(found)} links appear after rendering"
        if report["render"]
        else "no job links even after rendering - this board fetches its results "
        "from an API and needs a small adapter"
    )
    return report


def report(result: ScrapeResult) -> None:
    print("\n" + "-" * 70)
    if result.error:
        print(f"{result.company}: FAILED - {result.error}")
        return
    print(
        f"{result.company} ({result.adapter}): {len(result.jobs)} scraped, "
        f"{result.new_in_db} new, {result.skipped_known} already stored, "
        f"{result.expired} expired, {result.closed} closed"
    )


# --------------------------------------------------------------- commands


def cmd_add(args: argparse.Namespace) -> int:
    url = normalise_url(args.url)
    fetcher = Fetcher(delay=0.5, respect_robots=True)
    try:
        assessment = assess_url(url, fetcher)
    except Exception as exc:
        log.warning("could not check the URL (%s) - registering it anyway", exc)
        assessment = {"adapter": "", "render": False, "filters": None, "verdict": ""}

    if assessment["verdict"]:
        print(f"adapter : {assessment['adapter']}")
        if assessment.get("filters"):
            print(f"filters : {assessment['filters']}")
        print(f"verdict : {assessment['verdict']}")
        print()

    connection = db.connect()
    try:
        company_id, source_id = db.add_company(
            connection,
            name=args.name,
            short_name=args.short,
            careers_url=url,
            adapter=assessment["adapter"],
            filters=assessment.get("filters"),
            render=assessment["render"],
            website=derive_website(url),
        )
        connection.commit()
    finally:
        connection.close()

    print(f"registered {args.name!r} as {args.short!r} (company {company_id}, board {source_id})")
    print(
        f"\nNow scrape it:\n"
        f"  python3 -m jobscraper scrape --company {args.short}   # or --company {company_id}"
    )
    return 0


def cmd_scrape(args: argparse.Namespace) -> int:
    connection = db.connect()
    try:
        found = db.find_company(connection, args.company)
        if found is None:
            print(
                f"no company {args.company!r} - register it first:\n"
                '  python3 -m jobscraper add --name "Acme Corp" --short acme '
                '--url "https://acme.com/careers"',
                file=sys.stderr,
            )
            return 1
        if not found.get("url"):
            print(f"{found['name']!r} has no careers board registered", file=sys.stderr)
            return 1

        config = CompanyConfig(
            url=found["url"],
            name=found["name"],
            adapter=found["adapter"] or "",
            max_pages=found["max_pages"],
            render=bool(found["render"]),
            company_id=found["id"],
            source_id=found["source_id"],
        )
        fetcher = Fetcher()

        renderer = None
        try:
            if config.render:
                from .browser import BrowserRenderer

                renderer = BrowserRenderer()
            if args.url:
                result = scrape_one_job(
                    config, normalise_url(args.url), fetcher, renderer, connection
                )
            else:
                result = scrape_company(config, fetcher, renderer, connection)
        finally:
            if renderer is not None:
                renderer.close()
    finally:
        connection.close()

    report(result)
    return 0 if result.ok else 1


def cmd_remove(args: argparse.Namespace) -> int:
    connection = db.connect()
    try:
        found = db.find_company(connection, args.company)
        if found is None:
            print(f"no company {args.company!r}", file=sys.stderr)
            return 1
        tally = db.counts(connection, found["id"])
        if not args.yes:
            print(f"This deletes {found['name']!r} and all {tally['stored']} of its postings.")
            if input(f"Type {found['short_name']!r} to confirm: ").strip() != found["short_name"]:
                print("cancelled")
                return 1
        db.remove_company(connection, found["id"])
        connection.commit()
        print(f"removed {found['name']!r} ({tally['stored']} postings)")
    finally:
        connection.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s" if args.command == "scrape" else "%(levelname)-7s %(message)s",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    try:
        return {"add": cmd_add, "scrape": cmd_scrape, "remove": cmd_remove}[args.command](args)
    except db.NotConfigured as exc:
        # A configuration problem, not a bug - say so without a traceback.
        print(exc, file=sys.stderr)
        return 2
    except OperationalError as exc:
        print(db.explain_database_error(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
