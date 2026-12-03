"""Adapter registry and ATS detection."""

from __future__ import annotations

import logging

from ..http import Fetcher
from .ashby import AshbyAdapter
from .bamboohr import BambooHRAdapter
from .base import Adapter, Match, Options
from .generic import GenericAdapter
from .greenhouse import GreenhouseAdapter
from .ibm import IBMAdapter
from .lever import LeverAdapter
from .oraclecloud import OracleCloudAdapter
from .recruitee import RecruiteeAdapter
from .smartrecruiters import SmartRecruitersAdapter
from .workable import WorkableAdapter
from .workday import WorkdayAdapter

log = logging.getLogger(__name__)

#: Checked in order; `generic` is the guaranteed fallback and stays last.
ATS_ADAPTERS: list[type[Adapter]] = [
    GreenhouseAdapter,
    LeverAdapter,
    AshbyAdapter,
    WorkdayAdapter,
    OracleCloudAdapter,
    IBMAdapter,
    SmartRecruitersAdapter,
    WorkableAdapter,
    RecruiteeAdapter,
    BambooHRAdapter,
]

ALL_ADAPTERS: list[type[Adapter]] = [*ATS_ADAPTERS, GenericAdapter]
BY_NAME: dict[str, type[Adapter]] = {a.name: a for a in ALL_ADAPTERS}


def detect(
    url: str,
    fetcher: Fetcher | None = None,
    markup: str | None = None,
    allow_fetch: bool = True,
) -> tuple[type[Adapter], Match, str | None]:
    """Pick an adapter for `url`.

    Returns (adapter class, match, landing page markup if it was fetched).
    A company's own domain often just embeds an ATS board, so when the URL
    alone is inconclusive we look at the landing page HTML once and reuse it.
    """
    for adapter in ATS_ADAPTERS:
        hit = adapter.match(url)
        if hit:
            log.info("detected %s from URL (%s)", adapter.name, hit.params)
            return adapter, hit, markup

    if markup is None and allow_fetch and fetcher is not None:
        try:
            markup = fetcher.get_text(url)
        except Exception as exc:
            log.warning("could not load %s for detection: %s", url, exc)
            markup = None

    if markup:
        best: tuple[type[Adapter], Match] | None = None
        for adapter in ATS_ADAPTERS:
            hit = adapter.match(url, markup)
            if hit and (best is None or hit.confidence > best[1].confidence):
                best = (adapter, hit)
        if best:
            log.info("detected %s from page content (%s)", best[0].name, best[1].params)
            return best[0], best[1], markup

    return GenericAdapter, Match(GenericAdapter.name, {}, 0.1), markup


__all__ = [
    "ALL_ADAPTERS",
    "ATS_ADAPTERS",
    "BY_NAME",
    "Adapter",
    "Match",
    "Options",
    "detect",
]
