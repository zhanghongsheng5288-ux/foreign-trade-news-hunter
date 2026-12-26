"""Read Malaysian trade press releases from the official MATRADE feed."""
from __future__ import annotations

from news_diagnostics import archive, trace

from datetime import date
from http.client import HTTPException
import re
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

from news_sources_asia import BEIJING, fetch_html, notice_record, plain, safe_url


MATRADE_FEED = "https://www.matrade.gov.my/en/about-matrade/press-release?format=feed&type=rss"
MATRADE_HOSTS = frozenset({"www.matrade.gov.my", "matrade.gov.my"})
MATRADE_ARTICLE_PATH = "/en/about-matrade/press-release/"


def discover_local_notices(market, window: date) -> tuple[list[dict], bool, int]:
    """Return notices with dates from the source and its archive coverage."""
    if market.id != "my":
        return [], False, 0

    try:
        xml = fetch_html(MATRADE_FEED, MATRADE_HOSTS)
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I):
            return [], False, 1
        feed = ElementTree.fromstring(xml)
    except (OSError, ValueError, ElementTree.ParseError) as error:
        trace(MATRADE_FEED, error)
        return [], False, 1

    days = set()
    notices = {}
    unresolved = 0
    for item in feed.findall("./channel/item"):
        try:
            stamp = parsedate_to_datetime(item.findtext("pubDate", ""))
            if stamp.utcoffset() is None:
                raise ValueError("MATRADE item has no timezone")
            published = stamp.astimezone(BEIJING)
        except (ValueError, TypeError, OverflowError, IndexError):
            unresolved += 1
            continue

        day = published.date()
        days.add(day)
        if day != window:
            continue

        title = plain(item.findtext("title", ""))
        url = item.findtext("link", "").strip()
        body = plain(item.findtext("description", ""))
        if (not title or len(body) < 100 or not safe_url(url, MATRADE_HOSTS)
                or not urlsplit(url).path.startswith(MATRADE_ARTICLE_PATH)):
            unresolved += 1
            continue
        from news_local_sources import parsed_page, title_key
        try:
            page = parsed_page(fetch_html(url, MATRADE_HOSTS, limit=2_000_000, timeout=20))
            key = title_key(title)
            if not key or not any(key in title_key(t) for t in page.headings + [page.page_title]):
                raise ValueError("原文与目录标题不符")
            if len(title_key(" ".join(page.lines))) < len(key) + 120:
                raise ValueError("原文正文不足")
        except (OSError, HTTPException, ValueError) as error:
            trace(url, error, stage="原文")
            unresolved += 1
            continue
        notices[url] = notice_record(market, title, url, published, "timestamp", day)

    if not archive(MATRADE_FEED, days, window):
        return [], False, max(unresolved, 1)
    return list(notices.values()), True, unresolved
