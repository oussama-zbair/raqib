"""WhatsApp digest: a ready-to-paste summary sent to the owner on Telegram.

WhatsApp has no API to post to a Channel, so the job prepares the post and the owner
pastes it. Three times a day, Morocco time: from 09:00 (morning), 15:00 (evening)
and 21:00 (night). Each digest covers everything published since the previous one.

A slot that was missed (no run, Telegram down) is sent by the next run. Nothing new
means no message. WhatsApp formatting: *bold*, plain links (Telegram links are useless
to people without Telegram, so every line points to the official concours page).
"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.jobs.dedup import canonical_url, url_keys
from app.jobs.posted_state import PostedState
from app.matching.job_title import job_title
from app.notify.channel import AR_DAYS, AR_MONTHS, fmt_posts

log = logging.getLogger("whatsapp_digest")

def morocco_tz():
    """Morocco's current legal time, whatever the government decides.

    1. ``MOROCCO_UTC_OFFSET`` (e.g. "0" or "1"), a manual override for emergencies.
    2. The IANA database (``Africa/Casablanca``), which follows every official change
       (UTC+0, UTC+1, Ramadan). ``tzdata`` is installed at its latest version on every
       run, so a new decision reaches the job without a code change.
    3. UTC+0 if no database is available at all.
    """
    raw = os.environ.get("MOROCCO_UTC_OFFSET", "").strip()
    if raw:
        try:
            return timezone(timedelta(hours=float(raw)), "Morocco")
        except ValueError:
            log.warning("ignoring MOROCCO_UTC_OFFSET=%r", raw)
    try:
        return ZoneInfo("Africa/Casablanca")
    except Exception:  # noqa: BLE001 (no time zone data on this machine)
        log.warning("no time zone data, using UTC+0 for Morocco")
        return timezone.utc


TZ = morocco_tz()
MORNING_HOUR, EVENING_HOUR, NIGHT_HOUR = 9, 15, 21  # Morocco time
FIRST_DIGEST_HOURS = 12  # the very first digest covers the last 12 hours
PART_LIMIT = 3500  # Telegram allows 4096 characters per message
OFFICIAL = "https://www.emploi-public.ma/fr/concours/details/{uuid}"

STAGE_SECTIONS = [
    ("CONVOQUES", "📋 *لوائح المدعوين للكتابي*"),
    ("CONVOQUES_ORAL", "🎤 *لوائح المدعوين للشفوي*"),
    ("RESULTATS", "🏆 *النتائج النهائية*"),
]


# (start hour in Morocco, slot id, label). Change the hours here to move a digest.
SLOTS = [(MORNING_HOUR, "am", "الصباح"), (EVENING_HOUR, "pm", "المساء"), (NIGHT_HOUR, "night", "الليل")]


def due_slot(now: datetime) -> str:
    """The latest digest slot that has started, e.g. '2026-11-26-am'."""
    local = now.astimezone(TZ)
    started = [(h, sid) for h, sid, _ in SLOTS if local.hour >= h]
    if started:
        return f"{local.date().isoformat()}-{started[-1][1]}"
    return f"{(local.date() - timedelta(days=1)).isoformat()}-{SLOTS[-1][1]}"


def slot_label(now: datetime) -> str:
    local = now.astimezone(TZ)
    started = [label for h, _, label in SLOTS if local.hour >= h]
    return started[-1] if started else SLOTS[-1][2]


def _link(urls) -> str | None:
    key = next((k for k in url_keys(urls) if k.startswith("ep:")), None)
    return OFFICIAL.format(uuid=key[3:]) if key else next(iter(urls), None)


def _short_date(iso: str | None) -> str:
    if not iso:
        return ""
    d = date.fromisoformat(iso)
    return f"{d.day} {AR_MONTHS[d.month - 1]}"


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


def _announcement_block(e: dict) -> str:
    title = job_title(e.get("grade")) or _one_line(e.get("grade"))
    lines = [f"💼 *{title}* · {_one_line(e.get('administration'))}"]
    facts = []
    if e.get("deadline"):
        facts.append(f"⏳ آخر أجل: {_short_date(e['deadline'])}")
    if e.get("post_count"):
        facts.append(f"👥 {fmt_posts(e['post_count'], 'ar')}")
    if e.get("city"):
        facts.append(f"📍 {e['city']}")
    if facts:
        lines.append(" · ".join(facts))
    link = _link(e.get("urls", []))
    if link:
        lines.append(f"🔗 {link}")
    return "\n".join(lines)


def _stage_block(s: dict) -> str:
    title = job_title(s.get("grade")) or _one_line(s.get("grade"))
    first = f"🏛 {_one_line(s.get('administration'))}"
    if title:
        first += f" · *{title}*"
    if s.get("exam_date") and s.get("stage") != "RESULTATS":
        first += f" · 📅 {_short_date(s['exam_date'])}"
    lines = [first]
    link = _link([s.get("url")] if s.get("url") else [])
    if link:
        lines.append(f"🔗 {link}")
    return "\n".join(lines)


STAGE_RANK = {"CONVOQUES": 1, "CONVOQUES_ORAL": 2, "RESULTATS": 3}
MAX_PER_SECTION = 8  # a WhatsApp post people actually read; the rest is on the website


def _concours_key(urls) -> str | None:
    return next((k for k in url_keys(urls) if k.startswith("ep:")), None)


def _select(state: PostedState, since: str, now: datetime) -> tuple[list[dict], list[dict]]:
    """(new announcements, stage posts) since the last digest.

    Each concours appears once, at its most advanced stage (a concours whose list of
    invited candidates is already out is no longer "new").
    """
    today = now.astimezone(TZ).date().isoformat()
    latest: dict[str, dict] = {}
    for s in state.stages:
        if s.get("seeded") or s.get("telegram_message_id") is None:
            continue
        if (s.get("posted_at") or "") <= since:
            continue
        key = s["key"].split("#")[0]
        if key not in latest or STAGE_RANK.get(s["stage"], 0) > STAGE_RANK.get(latest[key]["stage"], 0):
            latest[key] = s
    stages = list(latest.values())
    new = [e for e in state.posted
           if (e.get("posted_at") or "") > since and (e.get("deadline") or "9999") >= today
           and _concours_key(e.get("urls", [])) not in latest]
    new.sort(key=lambda e: e.get("deadline") or "9999")  # closing soonest first
    stages.sort(key=lambda s: STAGE_RANK.get(s.get("stage"), 0))
    return new, stages


def build_parts(state: PostedState, since: str, now: datetime, site: str, telegram: str) -> list[str]:
    """One text digest split into paste-sized parts (kept for a text-only fallback)."""
    new, stages = _select(state, since, now)
    if not new and not stages:
        return []

    local = now.astimezone(TZ)
    moment = slot_label(now)
    header = (f"👁 *رقيب | ملخص المباريات*\n"
              f"📅 {AR_DAYS[local.weekday()]} {local.day} {AR_MONTHS[local.month - 1]} "
              f"{local.year} · {moment}")
    footer = (f"🌐 كل المباريات مع البحث: {site}/competitions\n"
              f"✈️ تيليجرام: {telegram}\n"
              f"🤝 شارك القناة مع من يبحث عن عمل")

    blocks: list[str] = []
    if new:
        blocks.append(f"🟢 *مباريات جديدة ({len(new)})*")
        blocks += [_announcement_block(e) for e in new[:MAX_PER_SECTION]]
        if len(new) > MAX_PER_SECTION:
            blocks.append(f"➕ و{len(new) - MAX_PER_SECTION} أخرى: {site}/competitions")
    for stage, title in STAGE_SECTIONS:
        items = [s for s in stages if s.get("stage") == stage]
        if items:
            blocks.append(f"{title} ({len(items)})")
            blocks += [_stage_block(s) for s in items[:MAX_PER_SECTION]]
            if len(items) > MAX_PER_SECTION:
                blocks.append(f"➕ و{len(items) - MAX_PER_SECTION} أخرى: "
                              f"{site}/competitions?tab=updates")

    parts: list[list[str]] = [[header]]
    size = len(header)
    for block in blocks:
        if size + len(block) + 2 > PART_LIMIT - len(footer):
            parts.append([])
            size = 0
        parts[-1].append(block)
        size += len(block) + 2
    parts[-1].append(footer)
    return ["\n\n".join(p) for p in parts]


# ---- one card per item: image + WhatsApp caption ----------------------------------
MAX_CARDS = 20  # per digest; the rest is linked to the website
CAPTION_LIMIT = 1000  # Telegram photo captions stop at 1024
EXAM_TBD = "سيعلن عنه لاحقا"
STAGE_TITLES = {
    "CONVOQUES": "📋 *لوائح المدعوين لاجتياز الاختبار الكتابي*",
    "CONVOQUES_ORAL": "🎤 *لوائح المدعوين لاجتياز الاختبار الشفوي*",
    "RESULTATS": "🏆 *النتائج النهائية*",
}


def _long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{AR_DAYS[d.weekday()]} {d.day} {AR_MONTHS[d.month - 1]} {d.year}"


def _specs(text: str | None, limit: int) -> str:
    specs = [s.strip() for s in (text or "").split(" / ") if s.strip()]
    if not specs or limit <= 0:
        return ""
    more = len(specs) - limit
    return " · ".join(specs[:limit]) + (f" (+{more})" if more > 0 else "")


def _cut(text: str | None, limit: int) -> str:
    text = _one_line(text)
    if text.count("(") != text.count(")"):  # the portal sometimes leaves brackets open
        text = " ".join(text.replace("(", " ").replace(")", " ").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fit(build) -> str:
    """Build a caption, dropping detail until it fits Telegram's caption limit."""
    for specs, width in ((4, 400), (2, 400), (0, 250), (0, 120)):
        text = build(specs, width)
        if len(text) <= CAPTION_LIMIT:
            return text
    return text[:CAPTION_LIMIT]


def announcement_card(e: dict) -> dict:
    def build(specs: int, width: int) -> str:
        lines = ["🟢 *مباراة جديدة*", "", f"🏛 *{_cut(e.get('administration'), width)}*"]
        if e.get("grade"):
            lines.append(f"💼 {_cut(e['grade'], width)}")
        sp = _specs(e.get("specialty"), specs)
        if sp:
            lines.append(f"🎓 {_cut(sp, width)}")
        facts = []
        if e.get("post_count"):
            facts.append(f"👥 {fmt_posts(e['post_count'], 'ar')}")
        if e.get("city"):
            facts.append(f"📍 {e['city']}")
        if facts:
            lines.append(" · ".join(facts))
        lines.append("")
        if e.get("deadline"):
            lines.append(f"⏳ آخر أجل: *{_long_date(e['deadline'])}*")
        exam = _long_date(e["exam_date"]) if e.get("exam_date") else EXAM_TBD
        lines.append(f"📝 الكتابي: {exam}")
        link = _link(e.get("urls", []))
        if link:
            lines += ["", f"🔗 التفاصيل: {link}"]
        return "\n".join(lines)

    return {"caption": _fit(build), "logo": e.get("logo_url")}


def stage_card(s: dict, today: str) -> dict:
    stage = s.get("stage")

    def build(specs: int, width: int) -> str:
        lines = [STAGE_TITLES.get(stage, "📋"), "", f"🏛 *{_cut(s.get('administration'), width)}*"]
        if s.get("grade"):
            lines.append(f"💼 {_cut(s['grade'], width)}")
        if s.get("city"):
            lines.append(f"📍 {s['city']}")
        if stage == "RESULTATS":
            lines += ["", "🎉 تهانينا للناجحين، وبالتوفيق للجميع"]
        elif s.get("exam_date") and s["exam_date"] >= today:
            lines += ["", f"📅 تاريخ الاختبار: *{_long_date(s['exam_date'])}*"]
        link = s.get("list_pdf_url") or _link([s.get("url")] if s.get("url") else [])
        if link:
            lines += ["", f"📄 اللائحة: {link}"]
        return "\n".join(lines)

    return {"caption": _fit(build), "logo": s.get("logo_url")}


def student_card(s: dict) -> dict:
    from app.matching.students import label

    lines = [f"🎓 *الطلبة* · {label(s.get('kind') or 'ETUDES', 'ar')}", "",
             f"*{_cut(s.get('title'), 300)}*"]
    if s.get("summary"):
        lines.append(_cut(s["summary"], 400))
    lines.append("")
    if s.get("published"):
        lines.append(f"📅 {_long_date(s['published'][:10])}")
    lines.append(f"🔗 التفاصيل: {s.get('url')}")
    return {"caption": "\n".join(lines)[:CAPTION_LIMIT], "logo": None, "student": True}


def build_cards(state: PostedState, since: str, now: datetime, site: str,
                telegram: str) -> tuple[list[dict], str]:
    """(cards, closing text): new concours first, then lists and results."""
    new, stages = _select(state, since, now)
    today = now.astimezone(TZ).date().isoformat()
    # New concours first: people can still apply. Lists and results fill the rest.
    students = [s for s in state.students
                if not s.get("seeded") and s.get("telegram_message_id") is not None
                and (s.get("posted_at") or "") > since]
    cards = ([announcement_card(e) for e in new] + [stage_card(s, today) for s in stages]
             + [student_card(s) for s in students])
    extra = len(cards) - MAX_CARDS
    closing = [f"🌐 كل المباريات مع البحث: {site}/competitions",
               f"✈️ تيليجرام: {telegram}",
               "🤝 شارك القناة مع من يبحث عن عمل"]
    if extra > 0:
        closing.insert(0, f"➕ و{extra} أخرى اليوم على الموقع: {site}/competitions")
    return cards[:MAX_CARDS], "\n".join(closing)


def _send_cards(chat_id: str, cards: list[dict], closing: str) -> None:
    """A short how-to, then one photo per item with its WhatsApp caption, then the
    closing text. Captions are plain text: the * stay as WhatsApp bold marks."""
    import time

    from app.notify.channel import TelegramError, _emblem, _request, fetch_image, student_image

    how = (f"📲 <b>{len(cards)} بطاقة جاهزة لقناة واتساب</b>\n\n"
           "لكل بطاقة:\n"
           "1️⃣ اضغط مطولا على البطاقة ← <b>نسخ</b> (ينسخ النص)\n"
           "2️⃣ افتح الصورة ← <b>مشاركة</b> ← واتساب ← قناة رقيب\n"
           "3️⃣ الصق النص كتعليق على الصورة، ثم أرسل\n\n"
           "على الحاسوب: زر الفأرة الأيمن على الصورة ← Copy Image، ثم Copy Text.")
    _request("sendMessage", {"chat_id": chat_id, "parse_mode": "HTML", "text": how})
    for card in cards:
        sent = False
        images = (student_image(),) if card.get("student") else (fetch_image(card.get("logo")), _emblem())
        for image in images:
            if image is None:
                continue
            try:
                _request("sendPhoto", {"chat_id": chat_id, "caption": card["caption"]},
                         files={"photo": image})
                sent = True
                break
            except TelegramError as exc:
                if exc.status != 400:
                    raise
        if not sent:
            _request("sendMessage", {"chat_id": chat_id, "text": card["caption"],
                                     "link_preview_options": {"is_disabled": True}})
        time.sleep(1.2)  # stay well under Telegram's per-chat rate limit
    _request("sendMessage", {"chat_id": chat_id, "text": closing,
                             "link_preview_options": {"is_disabled": True}})


def _send(chat_id: str, parts: list[str]) -> None:
    """One short instruction, then each part as a plain message.

    Plain text (no code block): it reads right-to-left like the real post, and
    "Copy" on the message copies exactly what goes into WhatsApp, *bold* marks included.
    """
    from app.notify.channel import _request

    total = len(parts)
    how = (f"📲 <b>ملخص واتساب جاهز</b> ({total} {'رسالة' if total == 1 else 'رسائل'})\n"
           "اضغط مطولا على الرسالة التالية ← <b>نسخ</b>، ثم الصقها في قناة واتساب.\n"
           "على الحاسوب: زر الفأرة الأيمن ← Copy Text.")
    _request("sendMessage", {"chat_id": chat_id, "parse_mode": "HTML", "text": how})
    for i, part in enumerate(parts, 1):
        if total > 1:
            _request("sendMessage", {"chat_id": chat_id, "text": f"⬇️ {i}/{total}"})
        _request("sendMessage", {
            "chat_id": chat_id,
            "text": part,  # no parse_mode: the * stay as WhatsApp bold marks
            "link_preview_options": {"is_disabled": True},
        })


def maybe_send(state: PostedState, chat_id: str, site: str, telegram: str,
               now: datetime | None = None, sender=_send_cards) -> int:
    """Send the digest cards when a new slot has started. Returns the number of cards."""
    if not chat_id:
        return 0
    now = now or datetime.now(timezone.utc)
    slot = due_slot(now)
    if state.last_digest_slot == slot:
        return 0
    since = state.last_digest_at or (now - timedelta(hours=FIRST_DIGEST_HOURS)).isoformat(
        timespec="seconds")
    cards, closing = build_cards(state, since, now, site, telegram)
    if cards:
        sender(chat_id, cards, closing)
        log.info("whatsapp digest sent: %d card(s)", len(cards))
    # Advance even when empty: the next digest starts from here.
    state.last_digest_slot = slot
    state.last_digest_at = now.isoformat(timespec="seconds")
    state.save()
    return len(cards)


__all__ = ["build_cards", "build_parts", "due_slot", "maybe_send", "canonical_url"]
