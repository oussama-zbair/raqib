"""Channel card: copy-ready layout (link in the text), image paths, caption limit."""
from __future__ import annotations

from datetime import date, timedelta

from app.db.models import CompetitionStage
from app.notify import channel as ch
from app.notify.channel import CAPTION_LIMIT, format_for_send, preview_text, sample_items


def _items():
    with_logo, without_logo = sample_items()
    return with_logo, without_logo


def test_card_layout_is_arabic_with_link_in_text():
    ann, _ = _items()
    lines = format_for_send(ann).split("\n")
    assert lines[0] == "🟢 <b>مباراة جديدة</b>"
    assert lines[2].startswith("🏛 <b>") and lines[3].startswith("💼 ")
    assert any(line.startswith("👥 ") for line in lines)
    assert any(line.startswith("⏳ آخر أجل:") for line in lines)
    link_line = "🔗 التفاصيل: https://www.emploi-public.ma/fr/concours/details/1"
    assert link_line in lines
    assert lines.index(link_line) < len(lines) - 1  # hashtags come last
    assert lines[-1].startswith("#")


def test_french_card_keeps_french_labels_and_falls_back_to_source_link():
    _, ann = _items()
    text = format_for_send(ann)
    assert text.startswith("🟢 <b>Nouveau concours</b>")
    assert "⏳ Date limite :" in text and "1 poste" in text
    assert "🔗 Détails : https://example.org/c/2" in text


def test_stage_card_carries_the_document_link():
    ann, _ = _items()
    conv = ann.model_copy(update={
        "stage": CompetitionStage.CONVOQUES, "exam_date": date.today() + timedelta(days=9),
        "list_pdf_url": "https://e/list.pdf"})
    assert "https://e/list.pdf" in format_for_send(conv)
    res = conv.model_copy(update={"stage": CompetitionStage.RESULTATS, "list_pdf_url": None})
    assert format_for_send(res).count(res.official_url) == 1


def test_long_card_keeps_the_link_and_fits_the_caption():
    ann, _ = _items()
    huge = ann.model_copy(update={
        "administration": "وزارة " * 400, "grade": "تقني " * 400,
        "specialty": " / ".join(f"تخصص {i}" for i in range(80)),
        "official_url": "https://www.emploi-public.ma/fr/concours/details/" + "a1b2" * 20})
    text = format_for_send(huge)
    assert len(text) <= CAPTION_LIMIT
    assert huge.official_url in text
    assert text.count("<b>") == text.count("</b>")
    assert "5 مناصب" in text and text.splitlines()[-1].startswith("#")


def test_ampersand_in_link_is_escaped_for_telegram_html():
    ann, _ = _items()
    ann = ann.model_copy(update={"official_url": "https://x.org/a?b=1&c=2"})
    assert "https://x.org/a?b=1&amp;c=2" in format_for_send(ann)


def test_post_without_logo_uses_the_default_image(monkeypatch):
    calls = []

    def fake_request(method, data, files=None):
        calls.append((method, files["photo"][0] if files else None, data.get("caption")))
        return {"ok": True, "result": {"message_id": 5}}

    monkeypatch.setattr(ch, "_request", fake_request)
    _, ann = _items()
    assert ann.logo_url is None
    assert ch.send_post(ann, "caption", "@RaqibEmploi") == 5
    assert calls[0] == ("sendPhoto", "morocco.png", "caption")


def test_post_with_logo_sends_the_logo(monkeypatch):
    calls = []

    def fake_request(method, data, files=None):
        calls.append((method, files["photo"][0] if files else None))
        return {"ok": True, "result": {"message_id": 6}}

    monkeypatch.setattr(ch, "_request", fake_request)
    monkeypatch.setattr(ch, "fetch_image", lambda url: ("logo.png", b"x", "image/png"))
    ann, _ = _items()
    ch.send_post(ann, "caption", "@RaqibEmploi")
    assert calls[0] == ("sendPhoto", "logo.png")


def test_default_image_asset_exists_and_is_a_png():
    name, data, ctype = ch._emblem()
    assert name == "morocco.png" and ctype == "image/png"
    assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_preview_text_names_image_and_caption_length():
    with_logo, without_logo = _items()
    first = preview_text(with_logo)
    assert "[image: logo https://example.org/logo.png]" in first
    assert f"/{CAPTION_LIMIT} chars]" in first
    assert "[image: default Raqib image" in preview_text(without_logo)
