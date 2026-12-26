from __future__ import annotations

from news_http import read_bounded
"""Direct official publication indexes for Korea and New Zealand."""

from datetime import date, datetime, timedelta
from html.parser import HTMLParser
import json
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

from news_discovery import BEIJING, OfficialRedirect, PublicationMetadata, plain, relevant, timestamp


KOREA = "https://www.korea.kr"
KOREA_RELEASES = KOREA + "/briefing/pressReleaseList.do"
NEW_ZEALAND = "https://www.customs.govt.nz"
NEW_ZEALAND_NOTICES = NEW_ZEALAND + "/api/news/items?" + urlencode({
    "parentId": 21341, "pageNumber": 1, "pageSize": 24, "sortAscending": "true", "sortBy": "Recent",
})
NZ_PUBLISHED = re.compile(r"\b\d{1,2}\.\d{2}\s*[ap]m\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}\b", re.I)
ISO_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
MAX_SOURCE_BYTES = 1_300_000


def read_source(url: str, domains: tuple[str, ...]) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with build_opener(OfficialRedirect(domains)).open(request, timeout=9) as response:
        data = read_bounded(response, MAX_SOURCE_BYTES)
        if len(data) > MAX_SOURCE_BYTES:
            raise ValueError("官方来源页面超过读取限额")
        return data.decode(response.headers.get_content_charset() or "utf-8", errors="replace")


def notice(market, title: str, url: str, stamp: datetime) -> dict:
    return {"market_id": market.id, "market": market.name, "region": market.region,
            "title": title, "url": url, "published": stamp.isoformat(),
            "publication_precision": "timestamp", "source_date": stamp.date().isoformat()}


class ReleaseLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.identifier = ""
        self.in_title = False
        self.title = []
        self.parts = []
        self.rows = {}

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            address = urlsplit(dict(attrs).get("href") or "")
            values = parse_qs(address.query).get("newsId", [])
            self.identifier = (values[0] if address.path == "/briefing/pressReleaseView.do"
                               and values and re.fullmatch(r"\d{9}", values[0]) else "")
            self.title.clear()
            self.parts.clear()
        if self.identifier and tag == "strong":
            self.in_title = True

    def handle_data(self, data):
        if self.identifier:
            self.parts.append(data)
            if self.in_title:
                self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "strong":
            self.in_title = False
        if tag == "a" and self.identifier:
            item_date = ISO_DAY.search(" ".join(self.parts))
            if self.title and item_date:
                self.rows[self.identifier] = (plain(" ".join(self.title)), date.fromisoformat(item_date[0]))
            self.identifier = ""


def korea(market, window: date) -> tuple[list[dict], bool, int]:
    domains = ("korea.kr",)
    rows = {}
    unresolved = 0
    for office in ("A00015", "B00003"):
        queries = urlencode({"repCode": office, "repCodeType": "정부부처",
                             "startDate": (window - timedelta(days=1)).isoformat(),
                             "endDate": (window + timedelta(days=1)).isoformat()})
        try:
            listing = ReleaseLinks()
            listing.feed(read_source(KOREA_RELEASES + "?" + queries, domains))
        except (OSError, ValueError):
            unresolved += 1
            continue
        if not listing.rows:
            unresolved += 1
        rows.update(listing.rows)
    if not rows:
        return [], False, 1
    days = {release_day for _, release_day in rows.values()}
    if min(days) > window or max(days) < window:
        return [], False, 1
    picked = [(identifier, title) for identifier, (title, release_day) in rows.items()
              if release_day == window and relevant(title)]
    result = []
    for identifier, title in picked[:7]:
        address = KOREA + "/briefing/pressReleaseView.do?newsId=" + identifier
        try:
            original = PublicationMetadata()
            original.feed(read_source(address, domains))
            times = {when for raw in original.published if (when := timestamp(raw)) is not None}
            if not times or title not in [plain(text) for text in original.titles]:
                raise ValueError("原文发布日期或标题未确认")
            for published in sorted(times):
                if published.date() == window:
                    result.append(notice(market, title, address, published))
                    break
        except (OSError, ValueError):
            unresolved += 1
    return result, True, unresolved + max(0, len(picked) - 7)


class Paragraphs(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.active = False
        self.chunks = []
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag in {"h1", "p"}:
            self.active = True
            self.chunks.clear()

    def handle_endtag(self, tag):
        if tag in {"h1", "p"} and self.active:
            self.paragraphs.append(plain("".join(self.chunks)))
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.chunks.append(data)


def new_zealand(market, window: date) -> tuple[list[dict], bool, int]:
    domains = ("customs.govt.nz",)
    response = json.loads(read_source(NEW_ZEALAND_NOTICES, domains))
    rows = response.get("results") if isinstance(response, dict) else None
    if not isinstance(rows, list) or not rows:
        return [], False, 1
    eligible = []
    dates = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            publication = datetime.strptime(row["publishDate"], "%d %b %Y").date()
        except (ValueError, KeyError, TypeError):
            continue
        dates.add(publication)
        title, path = row.get("title"), row.get("url")
        if (abs((publication - window).days) <= 1 and isinstance(title, str)
                and relevant(title) and isinstance(path, str)
                and path.startswith("/about-us/news/important-notices/")):
            eligible.append((title, path, publication))
    if not dates or min(dates) > window or max(dates) < window:
        return [], False, 1
    result, unresolved = [], 0
    for title, path, local_day in eligible[:6]:
        url = urljoin(NEW_ZEALAND, path).rstrip("/")
        try:
            original = Paragraphs()
            original.feed(read_source(url, domains))
            matches = {part for part in original.paragraphs if NZ_PUBLISHED.fullmatch(part)}
            if plain(title) not in original.paragraphs or len(matches) != 1:
                raise ValueError("原文发布日期或标题未确认")
            dated = re.sub(r"\s*([ap]m)\b", r"\1", matches.pop(), flags=re.I)
            local_time = datetime.strptime(dated, "%I.%M%p %d %B %Y")
            if local_time.date() != local_day:
                raise ValueError("公告列表与原文日期不一致")
            stamp = local_time.replace(tzinfo=ZoneInfo("Pacific/Auckland")).astimezone(BEIJING)
            if stamp.date() == window:
                result.append(notice(market, title, url, stamp))
        except (OSError, ValueError):
            unresolved += 1
    return result, True, unresolved + max(0, len(eligible) - 6)


def discover_local_notices(market, window: date) -> tuple[list[dict], bool, int]:
    return korea(market, window) if market.id == "kr" else new_zealand(market, window)
