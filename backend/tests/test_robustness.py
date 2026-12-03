import httpx
import pytest

from app.jobs.posted_state import PostedState
from app.scrapers import base


class _Item:
    def __init__(self, url, title):
        self.url, self.title = url, title
        self.source_name, self.summary, self.kind, self.published = "t", "", "news", None


def test_student_known_by_title(tmp_path):
    state = PostedState(tmp_path / "p.json")
    state.add_student(_Item("https://x/a", "Concours CRMEF 1759 postes"), 1)
    assert state.knows_student("https://x/a-2", "Concours  CRMEF 1759 postes!")
    assert not state.knows_student("https://x/b", "Autre titre")


def test_budget_stops_requests():
    base.start_budget(-1)
    try:
        with pytest.raises(base.FetchBudgetError):
            base.get_html(httpx.Client(), "https://example.invalid/")
    finally:
        base.start_budget(None)


def test_dead_host_trips_breaker():
    def boom(request):
        raise httpx.ConnectTimeout("slow")

    client = httpx.Client(transport=httpx.MockTransport(boom))
    base.start_budget(None)
    seen = 0
    try:
        for _ in range(10):
            try:
                base.get_html(client, "https://example.test/")
            except base.FetchBudgetError:
                seen += 1
            except httpx.ConnectTimeout:
                pass
        assert seen >= 1
    finally:
        base.start_budget(None)
