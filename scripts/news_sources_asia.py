"""Read trade announcements directly from Asian government sources."""

from __future__ import annotations

from news_diagnostics import archive, trace

from news_http import read_bounded

from datetime import date, datetime, timedelta
from html import unescape
from html.parser import HTMLParser
import json
import re
import unicodedata
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo


BEIJING = ZoneInfo("Asia/Shanghai")
TOKYO = ZoneInfo("Asia/Tokyo")
JAPAN_INDEX = "https://www.mof.go.jp/english/public_relations/whats_new/{year}customs_tariff.html"
VIETNAM_INDEX = "https://moit.gov.vn/tin-tuc/thi-truong-nuoc-ngoai"
KYRGYZ_INDEX = "https://customs.gov.kg/site/ru/master/customskg/"
KAZAKH_INDEX = "https://www.gov.kz/org/mti/press/news/{page}?lang=en"
JAPAN_HOSTS = frozenset({"www.mof.go.jp", "mof.go.jp"})
VIETNAM_HOSTS = frozenset({"moit.gov.vn", "www.moit.gov.vn"})
KYRGYZ_HOSTS = frozenset({"customs.gov.kg"})
KAZAKH_HOSTS = frozenset({"www.gov.kz", "gov.kz"})
JAPAN_DATE = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}\b")
JAPAN_TRADE = re.compile(
    r"\b(?:anti[ -]dumping|countervailing|safeguard|tariffs?|customs|imports?|exports?)\b",
    re.IGNORECASE,
)
VIETNAM_TRADE = re.compile(
    r"xuất khẩu|nhập khẩu|xuất nhập khẩu|hải quan|thuế quan|xuất xứ|phòng vệ thương mại|"
    r"biên mậu|thương mại hàng hóa|giao thương|giao nhận|chuỗi cung ứng|mua hàng|"
    r"triển lãm .{1,50} quốc tế|hội chợ .{1,50} quốc tế|logistics",
    re.IGNORECASE,
)
KYRGYZ_TRADE = re.compile(r"декларирован|ввоз|вывоз|импорт|экспорт|пункт.{,20}пропуска|пошлин|тариф|торгов|груз", re.IGNORECASE)
KAZAKH_TRADE = re.compile(
    r"\b(?:customs|tariffs?|imports?|exports?|trade|cross.border|logistics|ports?|transit|freight|shipment)\b",
    re.IGNORECASE,
)
KAZAKH_TRADE_ROLE = re.compile(r"\bministr(?:y|er) of trade and integration\b", re.IGNORECASE)
ROWS = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
ARTICLES = re.compile(r"<article\b[^>]*>(.*?)</article>", re.IGNORECASE | re.DOTALL)
SCRIPTS = re.compile(r"<script\b[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
LIST_ITEMS = re.compile(r"<li\b[^>]*>(.*?)</li>", re.IGNORECASE | re.DOTALL)
ANCHORS = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
VIETNAM_DATE = re.compile(r'<span\b[^>]*class="article-date"[^>]*>(.*?)</span>', re.IGNORECASE | re.DOTALL)
JAPAN_WRITE_DATE = re.compile(r'<p\b[^>]*class="writeDate"[^>]*>(.*?)</p>', re.IGNORECASE | re.DOTALL)
HEADLINE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
TAGS = re.compile(r"<[^>]+>")
MAX_PAGE = 700_000
MAX_ARTICLES = 5
REQUEST_TIMEOUT = 8


def plain(html: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", unescape(TAGS.sub(" ", html))).split())


def safe_url(url: str, hosts: frozenset[str]) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname in hosts and parsed.port in {None, 443}
                and parsed.username is None and parsed.password is None
                and not re.search(r"[\s<>()\\]", url))
    except ValueError:
        return False


class OfficialRedirect(HTTPRedirectHandler):
    def __init__(self, hosts: frozenset[str]):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_url(newurl, self.hosts):
            raise OSError("官方页面跳转到来源范围之外")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_html(url: str, hosts: frozenset[str], *, limit: int = MAX_PAGE, timeout: int = REQUEST_TIMEOUT) -> str:
    if not safe_url(url, hosts):
        raise OSError("官方来源地址无效")
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; Foreign Trade News Hunter/1.0)",
        "Accept": "text/html",
    })
    with build_opener(OfficialRedirect(hosts)).open(request, timeout=timeout) as response:
        payload = read_bounded(response, limit, transfer_seconds=2 * timeout)
        if len(payload) > limit:
            raise ValueError("官方页面超出读取上限")
        return payload.decode(response.headers.get_content_charset("utf-8"), errors="replace")


def japan_candidates(html: str, base: str) -> dict[str, tuple[date, str]]:
    results = {}
    for row in ROWS.findall(html):
        found = JAPAN_DATE.search(plain(row))
        if not found:
            continue
        day = datetime.strptime(found[0], "%B %d, %Y").date()
        for href, text in ANCHORS.findall(row):
            url, title = urljoin(base, unescape(href)), plain(text)
            if (safe_url(url, JAPAN_HOSTS)
                    and urlsplit(url).path.startswith("/english/policy/customs_tariff/")
                    and JAPAN_TRADE.search(title)):
                results.setdefault(url, (day, title))
    return results


def vietnam_candidates(html: str, base: str) -> tuple[dict[str, tuple[date, str]], set[date]]:
    results: dict[str, tuple[date, str]] = {}
    days = set()
    for block in ARTICLES.findall(html):
        found = VIETNAM_DATE.search(block)
        if not found:
            continue
        try:
            day = datetime.strptime(plain(found[1]), "%d/%m/%Y").date()
        except ValueError:
            continue
        days.add(day)
        for href, text in ANCHORS.findall(block):
            url, title = urljoin(base, unescape(href)), plain(text)
            if (title and VIETNAM_TRADE.search(title) and safe_url(url, VIETNAM_HOSTS)
                    and urlsplit(url).path.startswith("/tin-tuc/")
                    and urlsplit(url).path.endswith(".html")):
                results.setdefault(url, (day, title))
    return results, days


class ArticlePublication(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.time = ""

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        fields = dict(attrs)
        if fields.get("property") == "article:published_time":
            self.time = fields.get("content") or ""


def source_stamp(html: str, market_id: str, day: date) -> tuple[datetime, str] | None:
    if market_id == "jp":
        date_box = JAPAN_WRITE_DATE.search(html)
        match = date_box and JAPAN_DATE.search(plain(date_box[1]))
        if match and datetime.strptime(match[0], "%B %d, %Y").date() == day:
            # The archive and original agree on the release day. Noon is only the
            # sorting key. Consumers display the explicitly tagged local date.
            return datetime(day.year, day.month, day.day, 12, tzinfo=TOKYO).astimezone(BEIJING), "local_day"
        return None
    parser = ArticlePublication()
    parser.feed(html)
    try:
        stamp = datetime.fromisoformat(re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", parser.time))
    except ValueError:
        return None
    if stamp.utcoffset() is None or stamp.date() != day:
        return None
    return stamp.astimezone(BEIJING), "timestamp"


def source_documents(html: str):
    for script in SCRIPTS.findall(html):
        if not script.lstrip().startswith("{"):
            continue
        try:
            document = json.loads(script)
        except ValueError:
            continue
        if isinstance(document, dict):
            yield document


def timestamp(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(BEIJING) if parsed.utcoffset() is not None else None


def notice_record(market, title: str, url: str, published: datetime, precision: str, day: date) -> dict:
    return {
        "market_id": market.id, "market": market.name, "region": market.region,
        "title": title, "url": url, "published": published.isoformat(),
        "publication_precision": precision, "source_date": day.isoformat(),
    }


def kyrgyz_index(html: str) -> tuple[dict, set[date]]:
    for document in source_documents(html):
        if document.get("jsxPath") != "site/parts/last-news/last-news":
            continue
        props = document.get("props") or {}
        items = (props.get("items") or {}).get("hits") or []
        candidates, days = {}, set()
        for row in items:
            if not isinstance(row, dict) or row.get("type") != "customskg:article":
                continue
            data, published = row.get("data") or {}, row.get("publish") or {}
            title = plain(row.get("displayName") or "")
            href = data.get("contentTypeLink")
            stamp = timestamp(published.get("first"))
            if not isinstance(href, str) or stamp is None or not data.get("active"):
                continue
            if data.get("priority", 0) == 0:
                days.add(stamp.date())
            url = urljoin(KYRGYZ_INDEX, href)
            if (safe_url(url, KYRGYZ_HOSTS)
                    and urlsplit(url).path.startswith("/site/ru/master/customskg/news/")
                    and KYRGYZ_TRADE.search(title)):
                candidates.setdefault(url, (stamp, title))
        return candidates, days
    return {}, set()


def kyrgyz_notices(market, window: date) -> tuple[list[dict], bool, int]:
    try:
        candidates, days = kyrgyz_index(fetch_html(KYRGYZ_INDEX, KYRGYZ_HOSTS))
    except (OSError, ValueError) as error:
        trace(KYRGYZ_INDEX, error)
        return [], False, 1
    if not archive(KYRGYZ_INDEX, days, window):
        return [], False, 1
    selected = [(url, stamp, title) for url, (stamp, title) in candidates.items() if stamp.date() == window]
    unresolved = max(0, len(selected) - MAX_ARTICLES)
    notices = []
    for url, listed_stamp, listed_title in selected[:MAX_ARTICLES]:
        try:
            html = fetch_html(url, KYRGYZ_HOSTS)
            document = next((doc for doc in source_documents(html) if doc.get("jsxPath") == "article-item"), {})
        except (OSError, ValueError):
            unresolved += 1
            continue
        original = (document.get("props") or {}).get("item") or {}
        published = timestamp((original.get("publish") or {}).get("first"))
        title = plain(original.get("displayName") or "")
        expected_path = urlsplit(url).path.removeprefix("/site/ru/master")
        if (published != listed_stamp or title != listed_title or original.get("_path") != expected_path
                or not plain((original.get("data") or {}).get("content") or "")):
            unresolved += 1
            continue
        notices.append(notice_record(market, title, url, published, "timestamp", window))
    return notices, True, unresolved


def kazakh_index(html: str, base: str) -> tuple[dict, set[date]]:
    candidates, days = {}, set()
    for row in LIST_ITEMS.findall(html):
        date_tag = re.search(r"\b\d{1,2} [A-Z][a-z]+ \d{4}\b", plain(row))
        if not date_tag:
            continue
        try:
            day = datetime.strptime(date_tag[0], "%d %B %Y").date()
        except ValueError:
            continue
        for href, text in ANCHORS.findall(row):
            url, title = urljoin(base, unescape(href)), plain(text)
            if not safe_url(url, KAZAKH_HOSTS) or not re.fullmatch(r"/org/mti/press/news/details/\d+", urlsplit(url).path):
                continue
            days.add(day)
            if KAZAKH_TRADE.search(KAZAKH_TRADE_ROLE.sub("", title)):
                candidates.setdefault(url, (day, title))
    return candidates, days


def kazakh_notices(market, window: date) -> tuple[list[dict], bool, int]:
    days, candidates, unresolved = set(), {}, 0
    for page in range(1, 4):
        index = KAZAKH_INDEX.format(page=page)
        try:
            current, covered = kazakh_index(fetch_html(index, KAZAKH_HOSTS), index)
        except (OSError, ValueError) as error:
            trace(index, error)
            unresolved += 1
            break
        if not covered:
            trace(index, "目录未提取到带日期的记录")
            unresolved += 1
            break
        days.update(covered)
        candidates.update(current)
        if min(days) < window - timedelta(days=1):
            break
    if not archive(KAZAKH_INDEX.format(page=1), days, window):
        return [], False, max(unresolved, 1)
    selected = sorted(((url, day, title) for url, (day, title) in candidates.items()
                       if day in {window - timedelta(days=1), window}), key=lambda item: item[1], reverse=True)
    unresolved += sum(day == window for _, day, _ in selected[MAX_ARTICLES:])
    notices = []
    for url, day, listed_title in selected[:MAX_ARTICLES]:
        try:
            html = fetch_html(url, KAZAKH_HOSTS)
            original = next((doc for doc in source_documents(html) if doc.get("@type") == "Article"), {})
        except (OSError, ValueError):
            unresolved += 1
            continue
        published = timestamp(original.get("datePublished"))
        title = plain(original.get("headline") or "")
        canonical = original.get("url") or ""
        if (published is None or title != listed_title or not safe_url(canonical, KAZAKH_HOSTS)
                or urlsplit(canonical).path != urlsplit(url).path):
            unresolved += 1
            continue
        if published.date() == window:
            notices.append(notice_record(market, title, url, published, "timestamp", day))
    return notices, True, unresolved


def discover_local_notices(market, window: date) -> tuple[list[dict], bool, int]:
    if market.id == "kg":
        return kyrgyz_notices(market, window)
    if market.id == "kz":
        return kazakh_notices(market, window)
    if market.id not in {"jp", "vn"}:
        return [], False, 0
    japanese = market.id == "jp"
    index = JAPAN_INDEX.format(year=window.year) if japanese else VIETNAM_INDEX
    hosts = JAPAN_HOSTS if japanese else VIETNAM_HOSTS
    try:
        listing = fetch_html(index, hosts)
        if japanese:
            candidates = japan_candidates(listing, index)
            days = {day for day, _ in candidates.values()}
        else:
            candidates, days = vietnam_candidates(listing, index)
    except (OSError, ValueError) as error:
        trace(index, error)
        return [], False, 1
    if not archive(index, days, window):
        return [], False, 1

    # Vietnam publishes in UTC+7. The previous local day can contain the opening
    # hour of the Beijing reporting day.
    target_days = {window} if japanese else {window - timedelta(days=1), window}
    selected = sorted(((url, day, title) for url, (day, title) in candidates.items() if day in target_days),
                      key=lambda candidate: candidate[1], reverse=True)
    unresolved = sum(day == window for _, day, _ in selected[MAX_ARTICLES:])
    notices = []
    for url, day, indexed_title in selected[:MAX_ARTICLES]:
        try:
            original = fetch_html(url, hosts)
            stamp = source_stamp(original, market.id, day)
            headline = HEADLINE.search(original)
            headline_text = plain(headline[1]) if headline else ""
        except (OSError, ValueError):
            unresolved += 1
            continue
        if not stamp or not headline_text or headline_text != indexed_title:
            unresolved += 1
            continue
        published, precision = stamp
        if published.date() == window:
            notices.append(notice_record(market, headline_text, url, published, precision, day))
    return notices, True, unresolved
