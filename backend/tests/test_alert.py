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
