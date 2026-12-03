"""Scraper protocol + shared HTTP helper.

Every source (portal, ministry, aggregator, telegram) implements ``Scraper`` and
returns a list of ``RawAnnouncement``. The rest of the pipeline is source-agnostic, so
adding a new source is contained to a single module.
"""

from __future__ import annotations

import time
from typing import Protocol, runtime_checkable

import httpx
from tenacity import retry, retry_if_not_exception_type, stop_after_attempt, wait_exponential

from app.config import get_settings
from app.db.models import RawAnnouncement


@runtime_checkable
class Scraper(Protocol):
    #: Must match a row name in ``announcement_sources``.
    source_name: str

    def fetch(self) -> list[RawAnnouncement]:
        """Return raw announcements discovered on this source."""
        ...

class FetchBudgetError(Exception):
    """Raised, without any retry, when the run's time budget or the host's patience is gone."""


#: A source that fails this many requests in a row is treated as down for the rest of the run.
MAX_CONSECUTIVE_FAILURES = 6
_deadline: float | None = None
_failures: dict[str, int] = {}


def start_budget(seconds: float | None) -> None:
    """Start the run's fetch budget. After it, get_html fails at once instead of waiting."""
    global _deadline, _failures
    _deadline = None if seconds is None else time.monotonic() + seconds
    _failures = {}


def time_left() -> float:
    return float("inf") if _deadline is None else _deadline - time.monotonic()


def make_client() -> httpx.Client:
    settings = get_settings()
    read = settings.request_timeout_seconds
    return httpx.Client(
        headers={"User-Agent": settings.http_user_agent},
        timeout=httpx.Timeout(read, connect=min(8.0, read)),
        follow_redirects=True,
    )


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, max=4),
       retry=retry_if_not_exception_type(FetchBudgetError), reraise=True)
def get_html(client: httpx.Client, url: str) -> str:
    """GET with a short retry, returning decoded text. Bounded by the run budget."""
    if time_left() <= 0:
        raise FetchBudgetError("time budget used up")
    host = httpx.URL(url).host
    if _failures.get(host, 0) >= MAX_CONSECUTIVE_FAILURES:
        raise FetchBudgetError(f"{host}: {_failures[host]} requests failed in a row")
    try:
        resp = client.get(url)
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code >= 500 or exc.response.status_code in (403, 429):
            _failures[host] = _failures.get(host, 0) + 1  # a plain 404 is just a missing page
        raise
    except Exception:
        _failures[host] = _failures.get(host, 0) + 1
        raise
    _failures[host] = 0
    return resp.text
