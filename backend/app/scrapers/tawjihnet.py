"""Student news from tawjihnet.net (RSS feeds, allowed by its robots.txt).

Two feeds with different content: ``/feed/`` (bac, students, some jobs) and
``/actualites/feed/`` (school news: pre-selections, results). Items whose only category
is "jobs" are left out: the job side of Raqib already reads the official portal.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup

from app.db.models import StudentItem
from app.matching.students import classify
from app.scrapers.base import get_html, make_client

BASE = "https://www.tawjihnet.net"
FEEDS = ["/feed/", "/actualites/feed/"]
STUDENT_CATEGORIES = {"الباك", "الطلبة", "مستجدات", "الماستر", "الدكتوراه"}
JOB_ONLY = {"الوظائف"}
SUMMARY_LIMIT = 220
_SPACES = re.compile(r"\s+")


def _summary(html: str | None) -> str:
    text = BeautifulSoup(html or "", "lxml").get_text(" ", strip=True)
    text = _SPACES.sub(" ", text).replace("[…]", "").replace("[&#8230;]", "").strip()
    if len(text) > SUMMARY_LIMIT:
        text = text[:SUMMARY_LIMIT].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
    return text


def parse_feed(xml_text: str, source: str = "tawjihnet.net") -> list[StudentItem]:
    """Parse one RSS feed into student items (no network I/O)."""
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError:
        return []
    out: list[StudentItem] = []
    for it in root.findall(".//item"):
        title = _SPACES.sub(" ", (it.findtext("title") or "")).strip()
        url = (it.findtext("link") or "").strip()
        if not title or not url:
            continue
        cats = [c.text.strip() for c in it.findall("category") if c.text]
        if cats and set(cats) <= JOB_ONLY:
            continue
        if cats and not (set(cats) & STUDENT_CATEGORIES):
            continue
        try:
            published = parsedate_to_datetime(it.findtext("pubDate") or "")
        except (TypeError, ValueError):
            published = None
        out.append(StudentItem(
            source_name=source, url=url, title=title,
            summary=_summary(it.findtext("description")), published=published,
            categories=cats, kind=classify(title, cats),
        ))
    return out


class TawjihnetScraper:
    source_name = "tawjihnet.net"

    def fetch(self) -> list[StudentItem]:
        items: list[StudentItem] = []
        seen: set[str] = set()
        with make_client() as client:
            for path in FEEDS:
                try:
                    xml_text = get_html(client, BASE + path)
                except Exception:  # noqa: BLE001 (one feed failing must not stop the other)
                    continue
                for item in parse_feed(xml_text, self.source_name):
                    if item.url not in seen:
                        seen.add(item.url)
                        items.append(item)
        return items
