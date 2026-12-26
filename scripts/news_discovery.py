"""Discover dated trade announcements and check their official originals."""

from __future__ import annotations

from news_diagnostics import archive, trace, recording

from news_http import read_bounded

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from news_provider import _key, _request_json


BEIJING = ZoneInfo("Asia/Shanghai")
API = "https://api.deepseek.com/v1/tools"
SEARCH_RESULTS = 18
FETCH_PER_MARKET = 3
CONCURRENT_MARKETS = 12
REQUEST_TIMEOUT = 10
MARKET_ID = re.compile(r"[a-z]{2}")
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*")
TITLE_TRADE_TERMS = re.compile(
    r"关税|海关|进出口|进口|出口|检疫|口岸|港口|召回|"
    r"關稅|海關|進出口|進口|檢疫|口岸|港口|召回|"
    r"関税|税関|輸入|輸出|港湾|リコール|관세|통관|수출|수입|항만|리콜|"
    r"นำเข้า|ส่งออก|ศุลกากร|ท่าเรือ|hải quan|xuất khẩu|nhập khẩu|cảng biển|"
    r"մաքս|ներմուծ|արտահան|առևտր|երկակի նշանակության|ապրանքների ցանկ|"
    r"тамож|митниц|импорт|экспорт|пошлин|"
    r"جمارك|استيراد|تصدير|تعرفة|رسوم جمركية|موانئ|مرفأ|"
    r"\b(?:tariffs?|customs|imports?|importing|exports?|exporting|recalls?|quarantine|"
    r"excise(?:-equivalent)? dut(?:y|ies)|trade remedies|trade agreement|"
    r"freight|shipping|port closure|port operations|dual.use goods|trade measures?|"
    r"trade restrictions?|trade polic(?:y|ies)|cross-border trade|antidumping|anti-dumping|"
    r"aduan\w*|arancel\w*|despacho aduaneiro|importa\w*|exporta\w*|"
    r"com[eé]rcio exterior|comercio exterior|douan\w*|transbord\w*|portuaire|"
    r"Zoll\w*|Einfuhr\w*|Ausfuhr\w*|invoer\w*|uitvoer\w*|douane\w*|"
    r"be[ae]a cukai|kepabeanan|ekspor|impor|kastam|pelabuhan)\b",
    re.IGNORECASE,
)
EXCLUDE = re.compile(
    r"\b(?:drug seizure|narcotics seizure|award ceremony|farewell ceremony|job vacancies)\b|"
    r"禁毒|贩毒|販毒|组织人事|招录公告|颁奖|頒獎|性別平等|活動圓滿成功|"
    r"경연대회|역사적 가치|마약단속왕|마약수사관|수료식|ICT services exports|domestic trade turnover|telecommunication performance indicators",
    re.IGNORECASE,
)
PUBLICATION_LABEL = re.compile(
    r"^(?:published(?: on| at)?|publication date|release date|posted(?: on)?|date of publication|"
    r"发布时间|发布日期|發布時間|發布日期|発表日|公開日|게시일|등록일|"
    r"опубликовано|дата публикации|publi[ée] le|date de publication|"
    r"publicado(?: en| em| el)?|fecha de publicaci[oó]n|veröffentlicht am)\s*[:：]?\s*",
    re.IGNORECASE,
)
SOURCE_DATE = re.compile(
    r"(?:\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d{1,6})?(?:Z|[+-]\d{2}:?\d{2}))?"
    r"|\d{1,2}[-.]\d{1,2}[-.]\d{4}|\d{4}年\d{1,2}月\d{1,2}日"
    r"|(?:\d{1,2} [A-Za-z]{3,9} \d{4}|[A-Za-z]{3,9} \d{1,2},? \d{4}))"
)
MONTH_FORMATS = ("%d %B %Y", "%B %d %Y", "%d %b %Y", "%b %d %Y")
MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
ARMENIA_RESCUE_HOST = "rescue.mia.gov.am"
ARMENIA_RESCUE = f"https://{ARMENIA_RESCUE_HOST}"
ARMENIA_ROADS_INDEX = f"{ARMENIA_RESCUE}/en/all-news/"
ARMENIA_ROAD_SLUG = re.compile(r"(?:road|roads)-[a-z0-9-]{1,90}")
ARMENIA_HTML_LIMIT = 1_000_000
ARMENIA_ROADS_LIMIT = 3
NUXT_PAYLOAD = re.compile(r'<script\b(?=[^>]*\bid=["\']__NUXT_DATA__["\'])[^>]*>(.*?)</script>', re.DOTALL)
LARSI_ROAD = re.compile(r"\bStepantsminda\s*[-–—]\s*Larsi\s+highway\b", re.IGNORECASE)


@dataclass(frozen=True)
class Market:
    id: str
    name: str
    region: str
    query: str
    authorities: tuple[str, ...]
    fallback_query: str = ""


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    indexed_at: datetime | None


@dataclass(frozen=True)
class SearchPass:
    candidates: list[Candidate]
    official_links: int


def load_markets(config: Path) -> list[Market]:
    records = json.loads(config.read_text(encoding="utf-8"))
    if not isinstance(records, list) or not 1 <= len(records) <= 56:
        raise ValueError("市场清单需包含 1 到 56 个市场")
    markets = []
    identifiers = set()
    for item in records:
        if not isinstance(item, dict):
            raise ValueError("市场清单格式不正确")
        fields = [item.get(key) for key in ("id", "name", "region", "query")]
        if not all(isinstance(field, str) and field.strip() for field in fields):
            raise ValueError("市场清单缺少必填项")
        market_id, name, region, query = fields
        domains = item.get("authorities")
        fallback = item.get("fallback_query", "")
        if (not MARKET_ID.fullmatch(market_id) or market_id in identifiers or len(query) > 72
                or not isinstance(domains, list) or not domains
                or not all(isinstance(domain, str) and HOST.fullmatch(domain) for domain in domains)
                or not isinstance(fallback, str) or len(fallback) > 72):
            raise ValueError(f"市场清单配置异常（{market_id}）")
        markets.append(Market(market_id, name, region, query, tuple(domains), fallback))
        identifiers.add(market_id)
    return markets


def official_url(raw: str, authorities: tuple[str, ...]) -> str:
    if not isinstance(raw, str) or len(raw) > 2048 or re.search(r"[\s<>()\\]", raw):
        return ""
    try:
        url = urlsplit(raw)
        host = url.hostname
        if (url.scheme not in {"http", "https"} or not host or not HOST.fullmatch(host)
                or url.username is not None or url.password is not None or url.port not in {None, 443}
                or not url.path.strip("/") or
                not any(host == domain or host.endswith("." + domain) for domain in authorities)):
            return ""
    except ValueError:
        return ""
    query = urlencode([(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
                       if not key.lower().startswith("utm_")])
    return urlunsplit(("https", host, url.path, query, ""))


def timestamp(raw: str) -> datetime | None:
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return value.astimezone(BEIJING) if value.utcoffset() is not None else None


def plain(raw: str) -> str:
    value = MARKDOWN_IMAGE.sub("", unescape(raw))
    return " ".join(unicodedata.normalize("NFKC", value).split()).strip(" #*_>|")


def title_key(raw: str) -> str:
    return "".join(char for char in plain(raw).casefold() if char.isalnum())


def relevant(title: str) -> bool:
    return bool(TITLE_TRADE_TERMS.search(title) and not EXCLUDE.search(title))


def search_candidates(key: str, market: Market, query: str, window: date) -> SearchPass:
    # A short margin around the date accommodates the provider's UTC boundary.
    dated_query = f"{query} after:{window - timedelta(days=1)} before:{window + timedelta(days=2)}"
    result = _request_json(f"{API}/search", {
        "query": dated_query, "count": SEARCH_RESULTS, "need_content": False,
    }, key, "DeepSeek 新闻搜索", REQUEST_TIMEOUT)
    records = result.get("results")
    if not isinstance(records, list):
        raise RuntimeError("新闻搜索结果格式异常")
    matches = {}
    official = set()
    for row in records[:SEARCH_RESULTS]:
        if not isinstance(row, dict) or not isinstance(row.get("title"), str):
            continue
        url = official_url(row.get("url"), market.authorities)
        if url:
            official.add(url)
        title = plain(row["title"][:500])
        indexed_at = timestamp(row.get("date"))
        if (url and relevant(title) and
                (indexed_at is None or abs((indexed_at.date() - window).days) <= 1)):
            matches.setdefault(url, Candidate(url, title, indexed_at))
    candidates = sorted(matches.values(), key=lambda result: (
        result.indexed_at is None or result.indexed_at.date() != window,
        result.indexed_at is None,
    ))
    return SearchPass(candidates, len(official))


def official_query(market: Market) -> str:
    # Keep the query short so the provider's date operators fit as well.
    domain = market.authorities[0]
    phrase = market.query.split(" ", 1)[-1]
    available = 72 - len(domain) - len(" site:")
    return f"{phrase[:available].strip()} site:{domain}"


def parse_source_date(line: str) -> date | datetime | None:
    value = PUBLICATION_LABEL.sub("", plain(line)).strip(" []")
    if not SOURCE_DATE.fullmatch(value):
        return None
    if precise := timestamp(value):
        return precise
    numeric = re.split(r"[-.年月日]+", value.rstrip("日"))
    try:
        if len(numeric) == 3 and all(part.isdigit() for part in numeric):
            if len(numeric[0]) == 4:
                return date(*map(int, numeric))
            day, month, year = map(int, numeric)
            return date(year, month, day)
    except ValueError:
        return None
    for fmt in MONTH_FORMATS:
        try:
            return datetime.strptime(value.replace(",", ""), fmt).date()
        except ValueError:
            continue
    return None


def source_publication(lines: list[str], headline: int, candidate: Candidate,
                       window: date) -> tuple[datetime, str, str] | None:
    around = lines[max(0, headline - 4):headline] + lines[headline + 1:headline + 7]
    dates_found = [value for line in around if (value := parse_source_date(line)) is not None]
    if not dates_found:
        return None
    dates = {value.date() if isinstance(value, datetime) else value for value in dates_found}
    if dates != {window}:
        return None
    precise = {value for value in dates_found if isinstance(value, datetime)}
    if len(precise) == 1:
        return precise.pop(), "timestamp", window.isoformat()
    if not precise and candidate.indexed_at is not None and candidate.indexed_at.date() == window:
        return candidate.indexed_at, "local_day", window.isoformat()
    return None


class OfficialRedirect(HTTPRedirectHandler):
    def __init__(self, authorities: tuple[str, ...]) -> None:
        self.authorities = authorities

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https" or not official_url(newurl, self.authorities):
            raise ValueError("官方地址跳转到未配置的来源")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PublicationMetadata(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.titles = []
        self.published = []
        self.json_script = False
        self.script = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        name = (fields.get("property") or fields.get("name") or fields.get("itemprop") or "").lower()
        content = fields.get("content") or fields.get("datetime")
        if tag == "meta" and name in {"og:title", "twitter:title", "headline"} and content:
            self.titles.append(content)
        if tag in {"meta", "time"} and name in {
            "article:published_time", "datepublished", "pubdate", "dcterms.issued", "dc.date.issued",
        } and content:
            self.published.append(content)
        if tag == "script" and fields.get("type") == "application/ld+json":
            self.json_script = True
            self.script.clear()

    def handle_data(self, data):
        if self.json_script and len(data) < 240_000:
            self.script.append(data)

    def handle_endtag(self, tag):
        if tag != "script" or not self.json_script:
            return
        self.json_script = False
        try:
            data = json.loads("".join(self.script))
        except (ValueError, RecursionError):
            return
        blocks = data if isinstance(data, list) else [data]
        for block in blocks[:25]:
            group = block.get("@graph") if isinstance(block, dict) else None
            members = group if isinstance(group, list) else [block]
            for member in members[:25]:
                if not isinstance(member, dict):
                    continue
                title = member.get("headline")
                stamp = member.get("datePublished")
                if isinstance(title, str) and isinstance(stamp, str):
                    self.titles.append(title)
                    self.published.append(stamp)


def direct_publication(market: Market, candidate: Candidate) -> tuple[str, datetime] | None:
    request = Request(candidate.url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"})
    with build_opener(OfficialRedirect(market.authorities)).open(request, timeout=5) as page:
        if page.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
            return None
        raw = read_bounded(page, 900_000)
        if len(raw) > 900_000:
            return None
        html = raw.decode(page.headers.get_content_charset() or "utf-8", errors="replace")
    evidence = PublicationMetadata()
    evidence.feed(html)
    dates_found = {stamp for value in evidence.published if (stamp := timestamp(value.strip())) is not None}
    aliases = {title_key(candidate.title), title_key(re.split(r"\s[|–—-]\s", candidate.title, maxsplit=1)[0])}
    title = next((plain(value) for value in evidence.titles
                  if title_key(value) in aliases and relevant(value) and len(plain(value)) <= 230), "")
    if title and len(dates_found) == 1:
        from news_local_sources import parsed_page
        if len(title_key(" ".join(parsed_page(html).lines))) >= len(title_key(title)) + 120:
            return title, dates_found.pop()
    return None


def published_notice(market: Market, candidate: Candidate, title: str, stamp: datetime,
                     precision: str, source_day: str) -> dict:
    return {"market_id": market.id, "market": market.name, "region": market.region,
            "title": title, "url": candidate.url, "published": stamp.isoformat(),
            "publication_precision": precision, "source_date": source_day}


def verify_original(key: str, market: Market, candidate: Candidate, window: date,
                    local_sources=()) -> dict | None:
    url = urlsplit(candidate.url)
    if url.path.lower().endswith(".pdf") and local_sources:
        from news_local_sources import Publication, effective_day, safe_url, verify

        route = url.path + (f"?{url.query}" if url.query else "")
        for source in local_sources:
            if not (source.pdf and source.date_regex and not source.date_from_index
                    and safe_url(candidate.url, source.hosts) and source.href.search(route)):
                continue
            # A configured document parser reads the issuing body's date from the PDF itself.
            original = verify(source, Publication(candidate.title, candidate.url))
            if effective_day(original.published) != window:
                return None
            stamp = original.published
            if isinstance(stamp, datetime):
                return published_notice(market, candidate, original.title, stamp, "timestamp", window.isoformat())
            return published_notice(market, candidate, original.title,
                                    datetime.combine(window, datetime.min.time(), BEIJING),
                                    "local_day", window.isoformat())
    try:
        direct = direct_publication(market, candidate)
    except (OSError, HTTPException, ValueError, LookupError):
        direct = None
    if direct is not None:
        title, stamp = direct
        if stamp.date() == window:
            return published_notice(market, candidate, title, stamp, "timestamp", window.isoformat())
        return None
    response = _request_json(f"{API}/fetch", {"url": candidate.url},
                             key, "DeepSeek 新闻原文", REQUEST_TIMEOUT)
    markdown = response.get("content")
    if not isinstance(markdown, str) or len(markdown.strip()) < 120:
        return None
    # Only consider dates adjacent to a matching headline in the original.
    # Search snippets, arbitrary dates in the article and updated dates are
    # insufficient to establish initial publication.
    lines = [plain(line) for line in markdown[:24000].splitlines() if plain(line)]
    known_titles = [candidate.title, re.split(r"\s[|–—-]\s", candidate.title, maxsplit=1)[0]]
    fetched_title = response.get("title")
    if isinstance(fetched_title, str) and relevant(fetched_title):
        known_titles.append(plain(fetched_title[:500]))
    keys = {title_key(title) for title in known_titles if len(title_key(title)) >= 8}
    for index, line in enumerate(lines[:90]):
        if len(line) > 230 or title_key(line) not in keys or not relevant(line):
            continue
        if len(title_key(" ".join(lines[index + 1:index + 15]))) < 60:
            continue
        publication = source_publication(lines, index, candidate, window)
        if publication is not None:
            stamp, precision, source_date = publication
            return published_notice(market, candidate, line, stamp, precision, source_date)
    return None


class RescueRedirect(HTTPRedirectHandler):
    """Keep the dedicated official source reader within its public host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if official_url(newurl, (ARMENIA_RESCUE_HOST,)) != newurl or urlsplit(newurl).hostname != ARMENIA_RESCUE_HOST:
            raise ValueError("亚美尼亚道路来源重定向异常")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_rescue_page(url: str) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; TradeNewsReader/1.0)"})
    with build_opener(RescueRedirect()).open(request, timeout=REQUEST_TIMEOUT) as response:
        data = read_bounded(response, ARMENIA_HTML_LIMIT)
    if len(data) > ARMENIA_HTML_LIMIT:
        raise ValueError("亚美尼亚道路来源网页超过读取上限")
    return data.decode("utf-8")


def rescue_articles(html: str, date_field: str) -> dict[str, tuple[datetime, str]]:
    """Inspect the source's serialized article fields, including its UTC date."""
    match = NUXT_PAYLOAD.search(html)
    if match is None:
        raise ValueError("亚美尼亚道路网页没有可读的时间字段")
    payload = json.loads(match[1])
    if not isinstance(payload, list):
        raise ValueError("亚美尼亚道路网页时间格式异常")

    def field(obj: dict, name: str) -> str:
        index = obj.get(name)
        if type(index) is int and 0 <= index < len(payload) and isinstance(payload[index], str):
            return payload[index]
        return ""

    entries = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        slug = field(row, "slug")
        if not ARMENIA_ROAD_SLUG.fullmatch(slug):
            continue
        if date_field == "publication_date" and field(row, "status") != "published":
            continue
        stamp = timestamp(field(row, date_field))
        title = plain(field(row, "title"))
        if stamp is not None and title:
            entries[slug] = (stamp, title)
    return entries


class RescueRoadText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_main = False
        self.in_paragraph = False
        self.chunks = []
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.in_main = True
        elif self.in_main and tag == "p":
            self.in_paragraph = True
            self.chunks.clear()

    def handle_endtag(self, tag):
        if tag == "main":
            self.in_main = False
        elif tag == "p" and self.in_paragraph:
            self.paragraphs.append(plain("".join(self.chunks)))
            self.in_paragraph = False

    def handle_data(self, data):
        if self.in_main and self.in_paragraph:
            self.chunks.append(data)


def armenia_road_notices(market: Market, window: date) -> tuple[list[dict], int]:
    """Read the Rescue Service's latest cross-border Larsi road advisories."""
    index = rescue_articles(fetch_rescue_page(ARMENIA_ROADS_INDEX), "dateCreated")
    if not index:
        raise ValueError("亚美尼亚道路网页没有可核对的公告列表")
    index_days = {stamp.date() for stamp, _ in index.values()}
    if not archive(ARMENIA_ROADS_INDEX, index_days, window):
        return [], 1
    nearby = [slug for slug, (stamp, _) in sorted(index.items(), key=lambda item: (
        item[1][0].date() != window, abs((item[1][0].date() - window).days), -item[1][0].timestamp(),
    )) if abs((stamp.date() - window).days) <= 1]
    notices = []
    unresolved = sum(index[slug][0].date() == window for slug in nearby[ARMENIA_ROADS_LIMIT:])
    for slug in nearby[:ARMENIA_ROADS_LIMIT]:
        url = f"{ARMENIA_RESCUE}/en/articles/news/{slug}"
        try:
            html = fetch_rescue_page(url)
            metadata = rescue_articles(html, "publication_date").get(slug)
            if metadata is None:
                raise ValueError("道路通报的原文没有可确认的发布日期")
        except (OSError, ValueError):
            unresolved += 1
            continue
        published, title = metadata
        if published.date() != window:
            continue
        body = RescueRoadText()
        body.feed(html)
        for paragraph in body.paragraphs:
            if match := LARSI_ROAD.search(paragraph):
                clause = paragraph[match.start():].split(".", 1)[0]
                if not re.search(r"\b(?:open|closed|restrictions?|traffic|vehicles)\b", clause, re.IGNORECASE):
                    continue
                if re.fullmatch(r"Stepantsminda\s*[-–—]\s*Larsi highway is open for all types of vehicles",
                                clause, re.IGNORECASE):
                    title = "亚美尼亚救援部门通报斯特潘茨明达—拉尔西公路对各类车辆开放"
                    if any("closed for trucks with trailers" in other.casefold() for other in body.paragraphs):
                        title = "亚美尼亚通报部分道路暂停挂车通行，斯特潘茨明达—拉尔西公路开放"
                notices.append({
                    "market_id": market.id, "market": market.name, "region": market.region,
                    "title": title, "url": url, "published": published.isoformat(),
                    "publication_precision": "timestamp", "source_date": published.date().isoformat(),
                    "evidence": clause[:160],
                })
                break
    return notices, unresolved


def local_market_notices(market: Market, window: date) -> tuple[list[dict], bool, int]:
    if market.id in {"jp", "vn", "kg", "kz"}:
        from news_sources_asia import discover_local_notices
    elif market.id in {"us", "ca", "ar"}:
        from news_sources_americas import discover_local_notices
    elif market.id in {"kr", "nz"}:
        from news_sources_additional import discover_local_notices
    elif market.id == "my":
        from news_sources_malaysia import discover_local_notices
    elif market.id == "am" and ARMENIA_RESCUE_HOST in market.authorities:
        notices, unresolved = armenia_road_notices(market, window)
        return notices, True, unresolved
    else:
        return [], False, 0
    return discover_local_notices(market, window)


def discover_market(key: str | None, market: Market, window: date,
                    local_sources=()) -> tuple[list[dict], dict]:
    found: dict[str, Candidate] = {}
    ran = 0
    failures = 0
    search_errors: dict[str, int] = {}
    official_links = 0
    direct_checked = False
    source_checks = []
    direct_error = ""
    try:
        with recording() as direct_checks:
            notices, direct_checked, uncertain = local_market_notices(market, window)
    except (OSError, HTTPException, ValueError, RuntimeError, EOFError, LookupError, OverflowError) as error:
        from news_local_sources import reason
        direct_error = reason(error)
        notices, uncertain = [], 1
    if not direct_error:
        direct_error = next((item["stage"] + " " + item["issue"] for item in direct_checks if item["issue"]), "")
    if local_sources:
        from news_local_sources import scan_source

        source_notices = {item["url"]: item for item in notices}
        for source in local_sources:
            try:
                result = scan_source(source, market, window)
            except (OSError, HTTPException, ValueError, EOFError, LookupError, RuntimeError, OverflowError) as error:
                source_checks.append({"name": source.name, "index": source.index[0], "readable": False,
                                      "links": 0, "verified_originals": 0, "date_from": "", "date_to": "",
                                      "covered": False, "matched": 0, "issues": [f"来源解析异常 {type(error).__name__}"]})
                uncertain += 1
                continue
            source_checks.append(result.detail)
            direct_checked |= result.detail["covered"]
            uncertain += bool(result.detail["issues"])
            for notice in result.notices:
                source_notices[notice["url"]] = notice
        notices = list(source_notices.values())
    if key:
        for query in dict.fromkeys([market.query, official_query(market), market.fallback_query]):
            if not query:
                continue
            try:
                batch = search_candidates(key, market, query, window)
                ran += 1
                official_links += batch.official_links
            except RuntimeError as error:
                failures += 1
                detail = str(error)[:160]
                search_errors[detail] = search_errors.get(detail, 0) + 1
                continue
            for candidate in batch.candidates:
                found.setdefault(candidate.url, candidate)
            if (sum(candidate.indexed_at is not None and candidate.indexed_at.date() == window
                    for candidate in found.values()) >= 2):
                break
    known_urls = {notice["url"] for notice in notices}
    candidates = sorted((candidate for candidate in found.values() if candidate.url not in known_urls),
                        key=lambda item: item.indexed_at is None or item.indexed_at.date() != window)
    for item in candidates[:FETCH_PER_MARKET]:
        try:
            notice = verify_original(key, market, item, window, local_sources)
        except (OSError, HTTPException, EOFError, ValueError, RuntimeError):
            notice = None
        if notice is None:
            uncertain += 1
        else:
            notices.append(notice)
    if notices:
        detail = "已读取原文，日期按来源标注"
        if uncertain or failures:
            detail += "，部分其他线索待核"
        state = "verified"
    elif uncertain:
        state, detail = "incomplete", "有候选原文、日期或当地来源待核"
        direct_issue = next((source for source in source_checks if source["issues"]), None)
        if direct_issue:
            detail = f"{direct_issue['name']}：{direct_issue['issues'][-1]}"
    elif direct_checked and not failures:
        state, detail = "checked_no_match", "已读当地发布记录，未发现符合日期和主题的消息"
    elif not ran:
        state, detail = "failed", next(iter(search_errors), "未能核实当地来源，未启用补充检索")
    else:
        state = "incomplete"
        detail = "搜索未命中可核对的当期官方原文，当地来源需补查"
    if direct_error:
        detail += f"；专项来源 {direct_error}"
    return notices, {
        "direct_error": direct_error, "direct_checks": direct_checks, "id": market.id, "name": market.name, "region": market.region, "state": state,
        "found": len(notices), "detail": detail, "search_queries": ran,
        "search_failures": search_errors,
        "official_links": official_links, "direct_checked": direct_checked, "pending_candidates": uncertain,
        "local_sources": source_checks,
    }


# Supplemental editorial desks must never inflate the fixed market denominator.
SUPPLEMENTS = {
    "eu": ("欧盟", "欧洲"), "ec": ("厄瓜多尔", "拉美"),
    "cn": ("中国内地", "东亚及东南亚"), "tn": ("突尼斯", "非洲"),
}


def discover_markets(window: date, config: Path) -> tuple[list[dict], list[dict]]:
    from news_local_sources import load_sources

    markets = load_markets(config)
    local_sources = load_sources(Path(__file__).resolve().parent)
    extras = []
    if config.resolve() == Path(__file__).resolve().parent / "deploy" / "news-markets.json":
        extras = [Market(mid, name, region, "", ()) for mid, (name, region) in SUPPLEMENTS.items()
                  if mid in local_sources and not any(m.id == mid for m in markets)]
    key = _key("deepseek")
    with ThreadPoolExecutor(max_workers=min(len(markets), CONCURRENT_MARKETS)) as pool:
        def collect(market):
            extra = market in extras
            entries, check = discover_market(None if extra else key, market, window, local_sources.get(market.id, ()))
            check["supplemental"] = extra
            return entries, check
        results = list(pool.map(collect, markets + extras))
    return [notice for notices, _ in results for notice in notices], [check for _, check in results]
