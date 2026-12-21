"""Source-down alert: sent to the owner after 2 consecutive failed runs."""
from __future__ import annotations

from app.jobs.publish_channel import _alert_if_down
from app.jobs.posted_state import PostedState


def _run(state, status, sent):
    def fake_request(method, payload, **kw):
        sent.append(payload.get("text", ""))
        return {"ok": True, "result": {"message_id": 1}}

    import app.notify.channel as ch
    orig = ch._request
    ch._request = fake_request
    try:
        _alert_if_down(status, state, "12345", "@RaqibEmploi")
    finally:
        ch._request = orig


def test_first_failure_records_no_alert(tmp_path):
    state = PostedState(tmp_path / "s.json")
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
    assert not sent
    assert "emploi-public.ma" in state.sources_down


def test_second_consecutive_failure_triggers_alert(tmp_path):
    state = PostedState(tmp_path / "s.json")
    state.sources_down = ["emploi-public.ma"]
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
    assert len(sent) == 1 and "emploi-public.ma" in sent[0]


def test_recovery_clears_the_list_no_alert_on_next_failure(tmp_path):
    state = PostedState(tmp_path / "s.json")
    state.sources_down = ["emploi-public.ma"]
    _run(state, {"emploi-public.ma": "ok (31 items)"}, [])
    assert not state.sources_down  # cleared on recovery
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
    assert not sent  # first failure after recovery: no alert yet


def test_no_owner_id_means_no_alert(tmp_path):
    state = PostedState(tmp_path / "s.json")
    state.sources_down = ["emploi-public.ma"]
    state.sources_down.append("emploi-public.ma")  # already down
    # _alert_if_down with empty chat_id must not call _request at all
    import app.notify.channel as ch

    class Guard:
        def __getattr__(self, name):
            if name == "_request":
                raise AssertionError("_request must not be called without an owner")
            return getattr(ch, name)

    _alert_if_down({"emploi-public.ma": "FAILED"}, state, "", "@RaqibEmploi")


def test_one_alert_per_outage_and_it_survives_a_save(tmp_path):
    path = tmp_path / "s.json"
    sent: list = []
    for _ in range(4):  # four failed runs, each one a fresh process reading the file
        state = PostedState(path)
        _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
        state.save()
    assert len(sent) == 1
    state = PostedState(path)
    _run(state, {"emploi-public.ma": "ok (31 items)"}, sent)  # recovered
    state.save()
    for _ in range(2):  # a new outage alerts again
        state = PostedState(path)
        _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
        state.save()
    assert len(sent) == 2


def _down_state(tmp_path, alerted_hours_ago):
    """A state in the middle of an outage: down last run, alerted some hours ago."""
    from datetime import datetime, timedelta, timezone
    state = PostedState(tmp_path / "s.json")
    state.sources_down = ["emploi-public.ma"]
    state.sources_alerted = ["emploi-public.ma"]
    if alerted_hours_ago is not None:
        stamp = datetime.now(timezone.utc) - timedelta(hours=alerted_hours_ago)
        state.sources_alerted_at = {"emploi-public.ma": stamp.isoformat(timespec="seconds")}
    return state


def test_alert_repeats_after_12_hours_of_outage(tmp_path):
    state = _down_state(tmp_path, 12.5)
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
    assert len(sent) == 1 and "rappel" in sent[0]
    sent.clear()
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)  # next run: quiet again
    assert not sent


def test_no_repeat_before_12_hours(tmp_path):
    state = _down_state(tmp_path, 11)
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
    assert not sent


def test_alert_without_timestamp_repeats_once(tmp_path):
    state = _down_state(tmp_path, None)  # state file written before the repeat feature
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED (ConnectTimeout)"}, sent)
    assert len(sent) == 1
    assert "emploi-public.ma" in state.sources_alerted_at


def test_recovery_forgets_alert_time(tmp_path):
    state = _down_state(tmp_path, 1)
    _run(state, {"emploi-public.ma": "ok (31 items)"}, [])
    assert not state.sources_alerted and not state.sources_alerted_at


def test_failed_alert_send_is_retried_next_run(tmp_path):
    import app.notify.channel as ch
    state = PostedState(tmp_path / "s.json")
    state.sources_down = ["emploi-public.ma"]
    orig = ch._request

    def broken(method, payload, **kw):
        raise ch.TelegramError("boom", 500)
    ch._request = broken
    try:
        _alert_if_down({"emploi-public.ma": "FAILED"}, state, "12345", "@RaqibEmploi")
    finally:
        ch._request = orig
    assert not state.sources_alerted
    sent: list = []
    _run(state, {"emploi-public.ma": "FAILED"}, sent)
    assert len(sent) == 1


def test_returns_persistent_failures_even_without_owner(tmp_path):
    state = PostedState(tmp_path / "s.json")
    status = {"emploi-public.ma": "FAILED (ConnectTimeout)", "tawjihnet.net": "ok (20 items)"}
    assert _alert_if_down(status, state, "", "@RaqibEmploi") == set()  # first failure
    assert _alert_if_down(status, state, "", "@RaqibEmploi") == {"emploi-public.ma"}


class _DownJobSource:
    source_name = "emploi-public.ma"

    def fetch(self):
        raise TimeoutError("connect timeout")


def _real_run(tmp_path, monkeypatch):
    from app.config import get_settings
    from app.jobs import publish_channel
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "@RaqibEmploi")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("OWNER_CHAT_ID", "")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    get_settings.cache_clear()
    monkeypatch.setattr("time.sleep", lambda s: None)
    return publish_channel.run(state_path=tmp_path / "s.json", scrapers=[_DownJobSource()],
                               student_scrapers=[], sender=publish_channel.send_post)


def test_run_reports_job_source_down_from_second_failed_run(tmp_path, monkeypatch):
    first = _real_run(tmp_path, monkeypatch)
    assert "sources_down" not in first  # one failure can be a blip
    second = _real_run(tmp_path, monkeypatch)
    assert second["sources_down"] == ["emploi-public.ma"]


def _main_with(monkeypatch, tmp_path, summary):
    from app.jobs import publish_channel
    monkeypatch.setattr(publish_channel, "run", lambda **kw: summary)
    publish_channel.main(["--state", str(tmp_path / "s.json")])


def test_main_exits_red_when_a_job_source_is_down(tmp_path, monkeypatch):
    import pytest
    with pytest.raises(SystemExit) as exc:
        _main_with(monkeypatch, tmp_path, {"sources_down": ["emploi-public.ma"]})
    assert exc.value.code == 1


def test_main_stays_green_when_sources_are_fine(tmp_path, monkeypatch):
    _main_with(monkeypatch, tmp_path, {"posts": 0})
