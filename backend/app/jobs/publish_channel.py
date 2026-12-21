"""Channel publish job (cron): scrape, filter IT, dedup, post to the Telegram channel.

Run: ``python -m app.jobs.publish_channel [--dry-run] [--state PATH] [--save-state]``

* Posted state lives in ``state/posted.json`` (no database).
* ``--dry-run`` prints the posts instead of sending them and leaves the state file
  untouched unless ``--save-state`` is given (use it with a temporary ``--state`` file).
* One failing source never stops the run.
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.config import get_settings
from app.db.models import CompetitionStage, RawAnnouncement
from app.jobs.dedup import canonical_url, dedup_items, merge_group
from app.jobs.posted_state import DEFAULT_STATE_PATH, PostedState
from app.matching.it_filter import is_it_related, log_rejected
from app.notify.channel import (
    SEND_INTERVAL_SECONDS,
    TelegramError,
    channel_footer,
    format_for_send,
    format_student_post,
    format_update_post,
    send_post,
    send_student_post,
)
from app.scrapers.base import Scraper, make_client, start_budget
from app.scrapers.dreamjob_ma import DreamjobScraper
from app.scrapers.emploi_public import EmploiPublicScraper
from app.scrapers.tawjihnet import TawjihnetScraper
from app.scrapers.wadifapublic_ma import WadifaPublicScraper

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# httpx logs full request URLs at INFO, and Telegram URLs contain the bot token.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger("publish_channel")

# While a job source stays down, the owner alert is repeated this often.
ALERT_REPEAT_HOURS = 12

# wadifapublic.ma and dreamjob.ma answer GitHub's servers with HTTP 403 (bot protection),
# so they are not in the registry; their scrapers stay for local use and tests.
SCRAPERS: list[Scraper] = [EmploiPublicScraper()]
_UNUSED_IN_CI = (WadifaPublicScraper, DreamjobScraper)
# Student news (after-bac concours, CPGE, master, doctorate, lists, results).
STUDENT_SCRAPERS: list = [TawjihnetScraper()]
MAX_STUDENT_POSTS_PER_RUN = 5  # job posts must never be buried by a burst of lists
STUDENT_MAX_AGE_DAYS = 3
MAX_POSTS_PER_RUN = 15
DETAIL_DELAY_SECONDS = 1.0
_SEP = "-" * 40


_NOT_AN_ANNOUNCEMENT = re.compile(
    r"liste\s+des\s+convoqu|candidats?\s+convoqu|convocation|r[eé]sultats?\b|liste\s+(principale|d.attente)"
    r"|لائحة|لوائح|نتائج|المدعوين|الناجحين|المقبولين",
    re.IGNORECASE,
)


def _is_announcement(it: RawAnnouncement) -> bool:
    """Convocation lists and results are not job announcements (later stage)."""
    if it.stage != CompetitionStage.AVIS:
        return False
    return not _NOT_AN_ANNOUNCEMENT.search(it.title or "")


STAGE_MAX_AGE_DAYS = 2  # sources with a publication date: never post older stage items


def _is_stage_item(it: RawAnnouncement) -> bool:
    return it.stage != CompetitionStage.AVIS


def _select_stages(
    items: list[RawAnnouncement], state: PostedState, scrapers: list[Scraper]
) -> list[RawAnnouncement]:
    """New stage items (convocations, results), enriched, oldest first.

    The first time a source is watched, every stage item it lists is recorded as seen
    and nothing is posted: those lists were published before the channel existed.
    A convocation whose exam date is already past is recorded and skipped.
    """
    by_source = {s.source_name: s for s in scrapers}
    cutoff = date.fromordinal(date.today().toordinal() - STAGE_MAX_AGE_DAYS)
    picked: dict[str, RawAnnouncement] = {}
    for it in items:
        key = state.stage_key(it)
        if key in picked or state.knows_stage(it):
            continue
        feed = it.feed or it.source_name
        # The home page only shows the latest few updates: never old, never seeded.
        if feed not in state.seeded_sources and not feed.endswith(":home"):
            state.add_stage(it, None, seeded=True)
            continue
        if it.published is not None and it.published < cutoff:
            continue
        if (it.stage == CompetitionStage.CONVOQUES and it.exam_date
                and it.exam_date < date.today()):
            state.add_stage(it, None, seeded=True)
            continue
        picked[key] = it
    for name in {it.feed or it.source_name for it in items}:
        if name not in state.seeded_sources and not name.endswith(":home"):
            state.seeded_sources.append(name)
            log.info("first watch of %s stages: recorded without posting", name)
    out: list[RawAnnouncement] = []
    with make_client() as client:
        for it in picked.values():
            enrich = getattr(by_source.get(it.source_name), "enrich", None)
            if enrich:
                it = enrich(it, client)
                time.sleep(DETAIL_DELAY_SECONDS)
            out.append(it)
    # Listings are newest first; keep that order reversed so the channel reads in time order.
    out.reverse()
    return out


def _why(exc: Exception) -> str:
    """Short failure reason, e.g. 'HTTP 403' (unwraps tenacity's RetryError)."""
    last = getattr(exc, "last_attempt", None)
    if last is not None and last.exception() is not None:
        exc = last.exception()
    resp = getattr(exc, "response", None)
    if resp is not None:
        return f"HTTP {resp.status_code}"
    return type(exc).__name__


FETCH_BUDGET_SECONDS = 8 * 60  # after this, no new page is requested; posting goes on
OPTIONAL_STEPS_UNTIL_SECONDS = 4 * 60  # discovery and tracked pages only start before this
DISCOVERY_EVERY_DAYS = 7  # deep scan of the convocation listings
TRACKED_PER_RUN = 25  # concours pages re-read per run for new documents


def _follow(items: list[RawAnnouncement], state: PostedState) -> None:
    """Follow every concours we see. Fresh announcements start with a known baseline
    (no stage document yet); concours first seen through a stage list do not."""
    for it in items:
        key = canonical_url(it.source_url)
        state.track(key, baseline_known=(it.stage == CompetitionStage.AVIS
                                         and state.knows_url(it.source_url) is False))


def _discover(state: PostedState, scrapers: list[Scraper]) -> None:
    """Once a week: follow every concours whose written exam is recent or upcoming.

    The scan reads about 90 listing pages, so it runs weekly to keep our load on the
    portal low. New concours are still seen every run from the home page and listings.
    """
    today = date.today().isoformat()
    last = state.last_discovery
    if last and (date.today() - date.fromisoformat(last[:10])).days < DISCOVERY_EVERY_DAYS:
        return
    scraper = next((s for s in scrapers if hasattr(s, "discover_active")), None)
    if scraper is None:
        return
    horizon = date.fromordinal(date.today().toordinal() - 45)
    with make_client() as client:
        found = scraper.discover_active(client)
    for it in found:
        if it.exam_date and it.exam_date >= horizon:
            state.track(canonical_url(it.source_url), baseline_known=False)
    state.last_discovery = today
    log.info("discovery: %d convocation cards read, %d concours followed",
             len(found), len(state.tracked))


def _tracked_events(
    state: PostedState, scrapers: list[Scraper], skip: set[str]
) -> list[RawAnnouncement]:
    """Re-read followed concours pages; new stage documents become posts.

    On the first read of a concours with no known baseline, its existing documents are
    recorded without posting (they were published before we followed it).
    """
    from app.scrapers.emploi_public import ann_from_detail, stages_on_detail

    scraper = next((s for s in scrapers if hasattr(s, "detail_html")), None)
    if scraper is None:
        return []
    out: list[RawAnnouncement] = []
    with make_client() as client:
        for key in state.due_tracked(TRACKED_PER_RUN):
            uuid = key.split(":", 1)[1]
            url = f"https://www.emploi-public.ma/ar/تفاصيل/المباريات/{uuid}"
            html = scraper.detail_html(url, client)
            time.sleep(DETAIL_DELAY_SECONDS)
            if html is None:
                continue
            first = state.first_check(key)
            for stage in sorted(stages_on_detail(html), key=lambda s: list(CompetitionStage).index(s)):
                ann = ann_from_detail(html, url, stage)
                skey = state.stage_key(ann)
                if state.knows_stage(ann) or skey in skip:
                    continue
                if first:
                    state.add_stage(ann, None, seeded=True)
                else:
                    out.append(ann)
            state.mark_checked(key)
    return out


def _publish_students(state: PostedState, scrapers: list, sender, channel: str, dry_run: bool,
                      errors: list[str], status: dict[str, str]) -> int:
    """Post new student items, oldest first, at most MAX_STUDENT_POSTS_PER_RUN per run.

    The first time a source is read, what it already lists is recorded without posting.
    """
    from datetime import datetime, timedelta, timezone

    sent = 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=STUDENT_MAX_AGE_DAYS)
    for scraper in scrapers:
        try:
            items = scraper.fetch()
            status[scraper.source_name] = f"ok ({len(items)} items)"
        except Exception as exc:  # noqa: BLE001
            log.exception("student source %s failed", scraper.source_name)
            status[scraper.source_name] = f"FAILED ({_why(exc)})"
            continue
        feed = f"student:{scraper.source_name}"
        fresh = [i for i in items if not state.knows_student(i.url, i.title)]
        if feed not in state.seeded_sources:
            for item in fresh:
                state.add_student(item, None, seeded=True)
            state.seeded_sources.append(feed)
            log.info("first watch of %s: %d student items recorded", scraper.source_name, len(fresh))
            continue
        for item in fresh:
            if item.published and item.published < cutoff:
                state.add_student(item, None, seeded=True)  # too old to be news
        fresh = [i for i in fresh if not state.knows_student(i.url, i.title)]
        fresh.sort(key=lambda i: i.published or datetime.now(timezone.utc))
        unique: dict[str, object] = {}
        for i in fresh:  # one post per title, even if the feed lists it twice
            unique.setdefault(state._title_key(i.title) or i.url, i)
        fresh = list(unique.values())
        for item in fresh[: max(0, MAX_STUDENT_POSTS_PER_RUN - sent)]:
            text = format_student_post(item)
            if dry_run:
                print(f"{text}\n[button: {item.url}] [image: raqib student card]\n{_SEP}")
                message_id = None
            else:
                ok, message_id = _try_send(sender, state, f"student:{item.url}", errors,
                                           item, text, channel)
                time.sleep(SEND_INTERVAL_SECONDS)
                if not ok:
                    if state.gave_up(f"student:{item.url}"):
                        state.add_student(item, None, seeded=True)
                    state.save()
                    continue
            state.add_student(item, message_id)
            if not dry_run:
                state.save()
            sent += 1
    return sent


def _scrape(scrapers: list[Scraper]) -> tuple[list[RawAnnouncement], dict[str, str]]:
    """Fetch every source in isolation. Returns items and a per-source status."""
    items: list[RawAnnouncement] = []
    status: dict[str, str] = {}
    for scraper in scrapers:
        try:
            found = scraper.fetch()
            # Listing pages can repeat items. One concours page serves every stage on
            # emploi-public.ma, so an item is its URL *and* its stage.
            seen = {(i.source_url, i.stage) for i in items}
            for i in found:
                if (i.source_url, i.stage) not in seen:
                    seen.add((i.source_url, i.stage))
                    items.append(i)
            status[scraper.source_name] = f"ok ({len(found)} items)"
        except Exception as exc:  # noqa: BLE001
            log.exception("source %s failed", scraper.source_name)
            status[scraper.source_name] = f"FAILED ({_why(exc)})"
    return items, status


def _select_it(
    items: list[RawAnnouncement],
    state: PostedState,
    scrapers: list[Scraper],
    it_only: bool = False,
) -> tuple[list[RawAnnouncement], list[RawAnnouncement]]:
    """Return (IT items to consider, items already posted by URL).

    Items whose URL is known (posted or rejected earlier) cost nothing. New items are
    filtered on listing data; those the listing cannot judge (no specialty) are enriched
    from the detail page first. Items that pass are enriched for exam date and links.
    """
    by_source = {s.source_name: s for s in scrapers}
    fresh: list[RawAnnouncement] = []
    known_posted: list[RawAnnouncement] = []
    for it in items:
        if state.knows_url(it.source_url) or (it.detail_url and state.knows_url(it.detail_url)):
            if it.source_url not in state.rejected:
                known_posted.append(it)
            continue
        if not _is_announcement(it):
            state.reject(it.source_url)
            continue
        if it.deadline and it.deadline < date.today():
            state.reject(it.source_url)  # deadline passed, never post
            continue
        if not (it.grade or it.deadline):
            # Too thin for a card (dreamjob feed): kept only to confirm other sources.
            known_posted.append(it)
            continue
        fresh.append(it)

    selected: list[RawAnnouncement] = []
    with make_client() as client:
        for it in fresh:
            scraper = by_source.get(it.source_name)
            enrich = getattr(scraper, "enrich", None)
            enriched = it
            fetched = False
            ok, reason = is_it_related(it)
            if not ok and it.specialty is None and enrich and it.source_name != "dreamjob.ma":
                enriched = enrich(it, client)
                fetched = True
                time.sleep(DETAIL_DELAY_SECONDS)
                if enriched == it:
                    log.info("detail fetch gave nothing for %s, will retry next run", it.source_url)
                    continue
                ok, reason = is_it_related(enriched)
            if not ok and it_only:
                log_rejected(enriched, reason)
                state.reject(it.source_url)
                continue
            if enrich and not fetched:
                enriched = enrich(it, client)
                time.sleep(DETAIL_DELAY_SECONDS)
            log.info("%s item [%s] %s (%s)", "IT" if ok else "other", it.source_name, it.title, reason)
            selected.append(enriched)
    return selected, known_posted


def _alert_if_down(status: dict[str, str], state: PostedState,
                   owner_chat_id: str, channel: str) -> set[str]:
    """Alert the owner when a source has been down for 2+ consecutive runs.

    Returns the sources that failed in this run and in the run before (the persistent
    ones), whether or not an alert was sent. While the outage lasts, the alert is repeated
    every ALERT_REPEAT_HOURS. state.sources_down keeps the set that was down last run, so
    a source recovering and failing again starts a fresh outage.
    """
    failed = {src for src, s in status.items() if s.upper().startswith("FAILED")}
    persistent = failed & set(state.sources_down or [])
    state.sources_down = sorted(failed)
    # Forget the alert records of sources that recovered.
    alerted = set(state.sources_alerted or []) & failed
    alerted_at = {s: t for s, t in (state.sources_alerted_at or {}).items() if s in failed}
    state.sources_alerted = sorted(alerted)
    state.sources_alerted_at = alerted_at
    if not owner_chat_id:
        return persistent
    now = datetime.now(timezone.utc)
    due: dict[str, bool] = {}  # source -> True when it is a reminder (alert already sent)
    for src in persistent:
        if src not in alerted:
            due[src] = False
        elif _alert_is_old(alerted_at.get(src), now):
            due[src] = True  # no timestamp (older state file) also counts as old
    if not due:
        return persistent
    from app.notify.channel import TelegramError, _request

    for src in sorted(due):
        head = "\u26a0\ufe0f <b>Raqib alerte</b>"
        if due[src]:
            head += " (rappel)"
        msg = (f"{head}\n\n"
               f"La source <code>{src}</code> est en \u00e9chec depuis au moins "
               f"2 ex\u00e9cutions cons\u00e9cutives.\n\n"
               f"\u00c9tat : <code>{status.get(src, '?')}</code>\n\n"
               f"V\u00e9rifiez <code>state/last_run.json</code> ou l'onglet Actions sur GitHub.\n"
               f"Le canal continue \u00e0 poster d\u00e8s que la source r\u00e9pond \u00e0 nouveau.")
        try:
            _request("sendMessage", {"chat_id": owner_chat_id, "parse_mode": "HTML",
                                     "text": msg, "link_preview_options": {"is_disabled": True}})
            log.info("source-down alert sent for %s", src)
        except TelegramError as exc:
            log.warning("alert not sent: %s", exc)
            continue  # not recorded, so it is tried again next run
        alerted.add(src)
        alerted_at[src] = now.isoformat(timespec="seconds")
    state.sources_alerted = sorted(alerted)
    state.sources_alerted_at = alerted_at
    return persistent


def _alert_is_old(stamp: str | None, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(stamp or "") >= timedelta(hours=ALERT_REPEAT_HOURS)
    except ValueError:
        return True


def _may_send_here() -> bool:
    import os

    return os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get(
        "RAQIB_ALLOW_LOCAL_SEND") == "1"


def _safe(errors: list[str], step: str, fallback, fn, *args, **kwargs):
    """Run one step of the job; on any error, record it and return ``fallback``."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.exception("step %s failed", step)
        errors.append(f"{step}: {type(exc).__name__}: {str(exc)[:150]}")
        return fallback


def _try_send(sender, state: PostedState, key: str, errors: list[str], *args, **kwargs):
    """Send one post. Any error skips this post only; it is retried next run, then
    dropped after three refusals.

    Errors that would hit every post (bad token, bot removed from the channel) stop
    the run instead, so they show up as a red run.
    """
    try:
        message_id = sender(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, TelegramError) and exc.status in (401, 403):
            raise
        errors.append(f"{type(exc).__name__}: {str(exc)[:200]}")
        n = state.note_failure(key)
        log.warning("send failed (%d/%d) for %s: %s", n, state.MAX_SEND_FAILURES, key, exc)
        return False, None
    state.clear_failure(key)
    return True, message_id


def run(
    dry_run: bool = False,
    state_path: Path = DEFAULT_STATE_PATH,
    save_state: bool = False,
    scrapers: list[Scraper] | None = None,
    sender=send_post,
    max_posts: int = MAX_POSTS_PER_RUN,
    student_scrapers: list | None = None,
    student_sender=send_student_post,
) -> dict:
    # Tests that pass their own scrapers never touch the network for student news.
    if student_scrapers is None:
        student_scrapers = STUDENT_SCRAPERS if scrapers is None else []
    scrapers_are_live = scrapers is None
    scrapers = scrapers if scrapers is not None else SCRAPERS
    settings = get_settings()
    channel = settings.telegram_channel_id.strip()
    if not dry_run and not (channel and settings.telegram_bot_token):
        raise SystemExit("TELEGRAM_CHANNEL_ID and TELEGRAM_BOT_TOKEN are required (or use --dry-run)")
    real = sender is send_post or (student_sender is send_student_post and student_scrapers)
    if not dry_run and real and not _may_send_here():
        # Only the scheduled cloud run may post. A second copy of the job (a laptop, a
        # forgotten terminal) would read an older state file and post duplicates.
        raise SystemExit("Real sending only runs in GitHub Actions. Use --dry-run locally, "
                         "or set RAQIB_ALLOW_LOCAL_SEND=1 if you really mean it.")
    footer = channel_footer(channel, dry_run=dry_run)
    footer_channel = channel or ("@RaqibEmploi" if dry_run else "")

    state = PostedState(state_path)
    errors: list[str] = []
    started = time.monotonic()
    start_budget(FETCH_BUDGET_SECONDS if scrapers_are_live else None)
    items, status = _scrape(scrapers)
    stage_items = [it for it in items if _is_stage_item(it)]
    items = [it for it in items if not _is_stage_item(it)]

    # Every step below is isolated: one failing step is recorded and the run goes on.
    selected, known_posted = _safe(
        errors, "select announcements", ([], []),
        _select_it, items, state, scrapers, it_only=settings.publish_it_only)
    stage_posts = _safe(errors, "select stages", [], _select_stages, stage_items, state, scrapers)
    _safe(errors, "follow", None, _follow, items + stage_items, state)
    if time.monotonic() - started < OPTIONAL_STEPS_UNTIL_SECONDS:
        _safe(errors, "discovery", None, _discover, state, scrapers)
    else:
        log.warning("slow source: discovery skipped this run")
    if time.monotonic() - started < OPTIONAL_STEPS_UNTIL_SECONDS:
        stage_posts += _safe(errors, "tracked concours", [], _tracked_events, state, scrapers,
                             {state.stage_key(a) for a in stage_posts})
    else:
        log.warning("slow source: tracked concours skipped this run")
    # One concours can reach several stages in one run: post them in the portal's order
    # (written list, then oral list, then results) so each one replies to the previous.
    order = list(CompetitionStage)
    stage_posts.sort(key=lambda a: order.index(a.stage))
    sent = 0
    for ann in stage_posts[:max_posts]:
        text = format_for_send(ann)
        reply_to = state.thread_parent(ann)
        key = state.stage_key(ann)
        if dry_run:
            print(f"{text}\n[button: {ann.list_pdf_url or ann.source_url}] "
                  f"[reply to: {reply_to}] [image: {ann.logo_url or 'emblem'}]\n{_SEP}")
            message_id = None
        else:
            ok, message_id = _try_send(sender, state, key, errors,
                                       ann, text, channel, reply_to=reply_to)
            time.sleep(SEND_INTERVAL_SECONDS)
            if not ok:
                if state.gave_up(key):
                    state.add_stage(ann, None, seeded=True)  # never retried again
                state.save()
                continue
        state.add_stage(ann, message_id)
        if not dry_run:
            state.save()
        sent += 1

    new_posts: list[RawAnnouncement] = []
    updates: list[tuple[dict, RawAnnouncement, dict]] = []
    for group in dedup_items(selected + known_posted):
        merged = merge_group(group)
        entry = state.find(merged)
        if entry is None:
            if any(g in selected for g in group):
                new_posts.append(merged)
            continue
        for g in group:
            state.absorb(entry, g)
        changes = state.changes(entry, merged)
        if changes:
            updates.append((entry, merged, changes))

    # Listings are newest first: post oldest first so the channel reads chronologically.
    new_posts.reverse()
    stage_sent = sent
    budget = max(0, max_posts - sent)
    for ann in new_posts[:budget]:
        text = format_for_send(ann, footer_channel)
        key = canonical_url(ann.source_url)
        if dry_run:
            print(f"{text}\n[button: {ann.official_url or ann.source_url}] "
                  f"[image: {ann.logo_url or 'emblem'}] [sources: {ann.source_name}]\n{_SEP}")
            message_id = None
        else:
            ok, message_id = _try_send(sender, state, key, errors, ann, text, channel)
            time.sleep(SEND_INTERVAL_SECONDS)
            if not ok:
                if state.gave_up(key):
                    state.reject(ann.source_url)  # never retried again
                state.save()
                continue
        state.add_posted(ann, message_id)
        if not dry_run:
            state.save()  # persist after every send so a later failure never causes a re-post
        sent += 1
    if len(new_posts) > budget:
        log.info("%d more items wait for the next run", len(new_posts) - budget)

    for entry, ann, changes in updates:
        text = format_update_post(ann, changes, footer)
        if dry_run:
            print(f"{text}\n[reply to message {entry.get('telegram_message_id')}]\n{_SEP}")
        else:
            reply_to = entry.get("telegram_message_id")
            ok, _ = _try_send(sender, state, f"update:{entry.get('id')}", errors,
                              ann, text, channel, reply_to=reply_to, with_button=False)
            time.sleep(SEND_INTERVAL_SECONDS)
            if not ok:
                continue  # the change is detected again next run
        state.apply_changes(entry, changes)
        if not dry_run:
            state.save()

    student_sent = _safe(errors, "students", 0, _publish_students, state, student_scrapers,
                         student_sender, channel, dry_run, errors, status)
    if (not dry_run) or save_state:
        state.save()
    digest_parts = 0
    down_jobs: list[str] = []  # job sources down for 2+ runs in a row: the run turns red
    if not dry_run and sender is send_post:
        from app.jobs import whatsapp_digest

        digest_parts = _safe(errors, "whatsapp digest", 0, whatsapp_digest.maybe_send, state,
                             settings.owner_chat_id.strip(), settings.website_url,
                             f"https://t.me/{channel.lstrip('@')}")
        job_sources = {s.source_name for s in scrapers}
        down = _safe(errors, "source alert", set(), _alert_if_down, status, state,
                     settings.owner_chat_id.strip(), channel)
        down_jobs = sorted(down & job_sources)
        state.save()  # keep the outage record, or the alert never sees 2 runs in a row
    summary = {
        "sources": status,
        "posts": sent,
        "stage_posts": stage_sent,
        "student_posts": student_sent,
        "updates": len(updates),
        "whatsapp_cards": digest_parts,
        "dry_run": dry_run,
    }
    if down_jobs:
        summary["sources_down"] = down_jobs
    if errors:
        summary["errors"] = errors[:10]
    log.info("done: %s", summary)
    if not dry_run:
        _write_last_run(state_path, summary, items)
    return summary


def _write_last_run(state_path: Path, summary: dict, items: list[RawAnnouncement]) -> None:
    """state/last_run.json: what the last real run saw, readable without GitHub logs."""
    import json
    from datetime import datetime, timezone

    by_source: dict[str, dict[str, int]] = {}
    for it in items:
        s = by_source.setdefault(it.source_name, {})
        s[it.stage.value] = s.get(it.stage.value, 0) + 1
    payload = {
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **summary,
        "items_by_source_and_stage": by_source,
    }
    path = Path(state_path).with_name("last_run.json")
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        from app.jobs import public_export

        public_export.write(PostedState(state_path), payload,
                            Path(state_path).with_name("public.json"))
    except Exception:  # noqa: BLE001 (the website file must never break posting)
        log.exception("public.json not written")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Publish new concours to the Telegram channel.")
    parser.add_argument("--dry-run", action="store_true", help="print posts instead of sending")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH, help="posted state file")
    parser.add_argument(
        "--save-state", action="store_true", help="with --dry-run, still write the state file"
    )
    parser.add_argument(
        "--preview-sample", action="store_true",
        help="print two sample cards (no scraping, nothing sent) and exit"
    )
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.preview_sample:
        from app.notify.channel import preview_text, sample_items

        for item in sample_items():
            print(f"{preview_text(item)}\n{_SEP}")
        return
    try:
        summary = run(dry_run=args.dry_run, state_path=args.state, save_state=args.save_state)
    except Exception as exc:  # noqa: BLE001
        if not args.dry_run:
            _write_crash(args.state, exc)
        raise
    if summary.get("sources_down"):
        # Red run: a job source has failed 2+ runs in a row. State is still committed
        # because the workflow's commit step uses if: always().
        log.error("job source down: %s", ", ".join(summary["sources_down"]))
        sys.exit(1)


def _write_crash(state_path: Path, exc: Exception) -> None:
    """Record why a run stopped in state/last_run.json (GitHub logs need a login)."""
    import json
    from datetime import datetime, timezone

    token = get_settings().telegram_bot_token
    message = f"{type(exc).__name__}: {exc}"
    if token:
        message = message.replace(token, "<token>")
    path = Path(state_path).with_name("last_run.json")
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        previous = {}
    previous.update({
        "crashed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "crash": message[:400],
    })
    path.write_text(json.dumps(previous, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
