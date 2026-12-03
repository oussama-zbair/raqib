"""Student news: feed parsing, kinds, cards, and posting (first watch, cap, no repeat)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db.models import StudentItem
from app.jobs import publish_channel
from app.matching.students import classify, hashtags
from app.notify.channel import CAPTION_LIMIT, format_student_post
from app.scrapers.tawjihnet import parse_feed

FIX = Path(__file__).parent / "fixtures" / "students"


def test_feeds_parse_and_skip_job_only_items():
    main = parse_feed((FIX / "tawjihnet_feed.xml").read_text(encoding="utf-8"))
    news = parse_feed((FIX / "tawjihnet_actualites_feed.xml").read_text(encoding="utf-8"))
    assert main and news
    for it in main + news:
        assert it.title and it.url.startswith("https://www.tawjihnet.net/")
        assert it.published is not None and len(it.summary) <= 221
        assert not set(it.categories) <= {"الوظائف"} or not it.categories
    assert any(it.kind == "LISTE" for it in news)  # pre-selections and results


def test_kinds_from_generic_words():
    assert classify("Résultats Définitifs ENSA Maroc 2026") == "LISTE"
    assert classify("Listes d'attente Médecine 2026") == "LISTE"
    assert classify("inscription CPGE Maroc 2026 2027") == "CPGE"
    assert classify("Concours Master FSJES Agadir 2026") == "MASTER"
    assert classify("Inscription Doctorat CED 2026") == "DOCTORAT"
    assert classify("Bac INNIA Settat Concours Cycle Préparatoire") == "BAC"
    assert hashtags("CPGE") == "#الطلبة #CPGE"


def _item(n: int, hours_ago: float = 1.0) -> StudentItem:
    return StudentItem(source_name="tawjihnet.net", url=f"https://www.tawjihnet.net/x-{n}/",
                       title=f"Résultats ENSA {n}", summary="ملخص قصير",
                       published=datetime.now(timezone.utc) - timedelta(hours=hours_ago),
                       categories=["الباك"], kind="LISTE")


def test_student_card():
    text = format_student_post(_item(1))
    assert text.startswith("🎓 <b>الطلبة</b> · 📋 لوائح ونتائج")
    assert "<b>Résultats ENSA 1</b>" in text and "📰 المصدر: tawjihnet.net" in text
    assert text.endswith("#الطلبة #لوائح_ونتائج")
    long = _item(2).model_copy(update={"summary": "نص " * 600})
    assert len(format_student_post(long)) <= CAPTION_LIMIT


class _Feed:
    source_name = "tawjihnet.net"

    def __init__(self, items):
        self.items = items

    def fetch(self):
        return list(self.items)


def _run(tmp_path, monkeypatch, items, sender):
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "@RaqibEmploi")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    from app.config import get_settings
    get_settings.cache_clear()
    monkeypatch.setattr("time.sleep", lambda s: None)
    return publish_channel.run(state_path=tmp_path / "s.json", scrapers=[],
                               student_scrapers=[_Feed(items)], student_sender=sender,
                               sender=lambda *a, **k: 1)


def test_first_watch_seeds_then_posts_new_items_capped_and_once(tmp_path, monkeypatch):
    sent: list = []

    def sender(item, text, channel):
        sent.append(item.url)
        return 700 + len(sent)

    old = [_item(i) for i in range(3)]
    assert _run(tmp_path, monkeypatch, old, sender)["student_posts"] == 0  # recorded only
    new = [_item(i) for i in range(10, 18)] + [_item(99, hours_ago=24 * 10)]  # 8 new + 1 too old
    assert _run(tmp_path, monkeypatch, old + new, sender)["student_posts"] == 5  # the cap
    assert _run(tmp_path, monkeypatch, old + new, sender)["student_posts"] == 3  # the rest
    assert _run(tmp_path, monkeypatch, old + new, sender)["student_posts"] == 0  # never twice
    assert len(sent) == 8 and "https://www.tawjihnet.net/x-99/" not in sent
    saved = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))
    assert sum(1 for s in saved["students"] if s.get("telegram_message_id")) == 8


def test_a_refused_student_post_is_skipped_not_fatal(tmp_path, monkeypatch):
    from app.notify.channel import TelegramError

    def ok(item, text, channel):
        return 1

    _run(tmp_path, monkeypatch, [], ok)  # first watch of an empty feed

    def picky(item, text, channel):
        if item.url.endswith("x-1/"):
            raise TelegramError("sendPhoto", 400, "bad caption")
        return 2

    res = _run(tmp_path, monkeypatch, [_item(1), _item(2)], picky)
    assert res["student_posts"] == 1 and "bad caption" in res["errors"][0]


def test_students_reach_the_website_and_the_whatsapp_cards(tmp_path):
    from app.jobs import public_export
    from app.jobs.posted_state import PostedState
    from app.jobs.whatsapp_digest import build_cards
    state = PostedState(tmp_path / "s.json")
    state.add_student(_item(1, hours_ago=1), 42)
    state.add_student(_item(2, hours_ago=5), None, seeded=True)  # older: listed second
    out = public_export.build(state, {})
    assert [s["title"] for s in out["students"]] == ["Résultats ENSA 1", "Résultats ENSA 2"]
    # No Telegram ids on the website (checked by key: a timestamp can contain "42").
    assert all("telegram_message_id" not in s and 42 not in s.values() for s in out["students"])
    now = datetime.now(timezone.utc)
    cards, _ = build_cards(state, (now - timedelta(hours=2)).isoformat(), now, "https://s", "https://t")
    student = [c for c in cards if c.get("student")]
    assert len(student) == 1 and student[0]["caption"].startswith("🎓 *الطلبة*")
