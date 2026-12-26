"""Read recurring official archives and verify the documents they publish."""

from __future__ import annotations

from news_http import read_bounded

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
import json
from pathlib import Path
import re
import socket
import sys
import ssl
from subprocess import run, SubprocessError
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from news_discovery import BEIJING, EXCLUDE, HOST, PublicationMetadata, parse_source_date, plain, relevant, title_key


MAX_DOCUMENT = 2_000_000
MAX_PDF = 5_000_000
TIMEOUT = 8
MAX_ORIGINALS = 8
TAG = re.compile(r"<[^>]+>")
CHALLENGE = re.compile(r"^(?:just a moment|client challenge|access denied|attention required|request rejected|403 forbidden|checking your browser|verify you are human|service unavailable|page not found|404 not found|captcha)(?:\W|$)", re.I)
BLOCK = {"article", "aside", "div", "footer", "h1", "h2", "h3", "header", "li", "main", "nav",
         "p", "section", "time", "tr", "td", "br"}
HIDDEN = {"script", "style", "noscript", "template", "svg"}
ARTICLE_TIME = re.compile(
    r'<time\b(?=[^>]*(?:entry-date|published|pubdate|datePublished|publish-date))[^>]*\bdatetime=["\']([^"\']+)',
    re.I,
)


class SourceReadError(ValueError):
    """A retrievable explanation of an incomplete source check."""


@dataclass(frozen=True)
class Publication:
    title: str
    url: str
    published: date | datetime | None = None
    attachment_url: str = ""


@dataclass(frozen=True)
class LocalSource:
    market: str
    name: str
    index: tuple[str, ...]
    hosts: tuple[str, ...]
    href: re.Pattern
    terms: re.Pattern | None
    date_regex: re.Pattern | None
    title_regex: re.Pattern | None
    index_rows: re.Pattern | None
    formats: tuple[str, ...]
    months: dict[str, int]
    zone: ZoneInfo | None
    pdf: bool
    limit: int
    metadata_date: bool
    date_from_index: bool
    url_template: str
    index_decode: str
    rewrite: tuple[re.Pattern, str] | None
    timeout: int
    strict_terms: bool
    ocr_pdf: bool
    url_date: re.Pattern | None = None
    article_body: str = ""


@dataclass
class SourceResult:
    notices: list[dict]
    detail: dict


def load_sources(path) -> dict[str, list[LocalSource]]:
    sources: dict[str, list[LocalSource]] = {}
    for filename in sorted(path.glob("news_sources_*.json")):
        for row in json.loads(filename.read_text(encoding="utf-8")):
            hosts = tuple(row["hosts"])
            if not hosts or not all(HOST.fullmatch(host) for host in hosts):
                raise ValueError(f"无效的当地来源域名 {filename.name}: {row['name']}")
            index = row["index"] if isinstance(row["index"], list) else [row["index"]]
            if not index or len(index) > 5:
                raise ValueError(f"无效的当地来源目录 {filename.name}: {row['name']}")
            source = LocalSource(
                row["market"], row["name"], tuple(index), hosts, re.compile(row["href"], re.I),
                *(re.compile(row[key], re.I) if row.get(key) else None
                  for key in ("terms", "date_regex", "title_regex", "index_rows")),
                tuple(row.get("formats", ())), {key.casefold().strip("."): val for key, val in row.get("months", {}).items()},
                ZoneInfo(row["zone"]) if row.get("zone") else None, row.get("pdf", False),
                min(MAX_ORIGINALS, max(1, row.get("limit", MAX_ORIGINALS))),
                row.get("metadata_date", True), row.get("date_from_index", False),
                row.get("url_template", ""), row.get("index_decode", ""),
                (re.compile(row["rewrite"][0]), row["rewrite"][1]) if row.get("rewrite") else None,
                min(24, max(3, row.get("timeout", TIMEOUT))),
                row.get("strict_terms", False),
                row.get("ocr_pdf", False),
                re.compile(row["url_date"], re.I) if row.get("url_date") else None,
                row.get("article_body", ""),
            )
            sources.setdefault(source.market, []).append(source)
    return sources


def safe_url(address: str, hosts: tuple[str, ...]) -> bool:
    try:
        url = urlsplit(address)
        host = url.hostname
        return bool(
            url.scheme == "https" and host and any(host == domain or host.endswith("." + domain) for domain in hosts)
            and url.username is None and url.password is None and url.port in (None, 443)
            and not re.search(r"[\s<>()\\]", address) and len(address) <= 2_048
        )
    except ValueError:
        return False


class SourceRedirect(HTTPRedirectHandler):
    def __init__(self, hosts: tuple[str, ...]) -> None:
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_url(newurl, self.hosts):
            raise SourceReadError("跳转到未配置的站点")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def reason(error: Exception) -> str:
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, URLError):
        error = error.reason
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "连接或读取超时"
    if isinstance(error, socket.gaierror):
        return "DNS 解析失败"
    if isinstance(error, ssl.SSLError):
        return "TLS 证书或握手失败"
    if isinstance(error, SourceReadError):
        return str(error)
    if isinstance(error, ValueError) and str(error) in {"超过读取上限", "解压后超出读取上限"}:
        return str(error)
    return f"读取失败（{type(error).__name__}）"


def decode_document(raw: bytes, charset: str | None) -> str:
    declared = re.search(rb'<meta[^>]{0,300}\bcharset=["\']?([a-zA-Z0-9_\-]+)', raw[:12_000], re.I)
    encoding = charset or (declared[1].decode("ascii") if declared else None) or "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def pdf_text(raw: bytes, ocr: bool) -> str:
    if not raw[-8_192:].rstrip(b" \r\n\t\0").endswith(b"%%EOF"):
        raise SourceReadError("PDF 文件末尾缺失，下载可能中断")
    try:
        text = run(["pdftotext", "-f", "1", "-l", "3", "-layout", "-", "-"],
                   input=raw, capture_output=True, check=True, timeout=7).stdout.decode("utf-8")
    except FileNotFoundError:
        # Limit work on untrusted PDF input to a separate, time-bounded process.
        try:
            helper = Path(__file__).with_name("pdf_extract.py")
            result = run([sys.executable, "-B", str(helper)], input=raw, capture_output=True, timeout=10)
            if result.returncode == 2:
                raise SourceReadError("缺少 PDF 工具，请安装 pdftotext 或 pypdf")
            result.check_returncode()
            text = result.stdout.decode("utf-8")
        except (OSError, SubprocessError, UnicodeError) as error:
            raise SourceReadError("PDF 备用文字提取失败或超时") from error
    except (OSError, SubprocessError, UnicodeError) as error:
        raise SourceReadError("PDF 无法提取文字") from error
    if len(title_key(text)) >= (120 if ocr else 80):
        return text
    if not ocr:
        raise SourceReadError("PDF 为扫描件或没有可读取正文")
    try:
        with TemporaryDirectory(prefix="news-ocr-") as folder:
            prefix = str(Path(folder) / "page")
            run(["pdftoppm", "-f", "1", "-l", "2", "-scale-to", "2200", "-png", "-", prefix],
                input=raw, capture_output=True, check=True, timeout=9)
            pages = sorted(Path(folder).glob("page-*.png"))
            text = "\n".join(run(["tesseract", str(page), "stdout", "-l", "eng", "--psm", "3"],
                                 capture_output=True, check=True, timeout=8).stdout.decode("utf-8")
                             for page in pages)
    except FileNotFoundError as error:
        raise SourceReadError(f"缺少扫描件识别工具 {error.filename}") from error
    except (OSError, SubprocessError, UnicodeError) as error:
        raise SourceReadError("扫描件 OCR 渲染或识别失败") from error
    if len(title_key(text)) < 120:
        raise SourceReadError("扫描件 OCR 正文过短")
    return text


@lru_cache(maxsize=80)
def fetch(address: str, hosts: tuple[str, ...], pdf: bool = False, timeout: int = TIMEOUT,
          *, ocr: bool = False) -> str:
    if not safe_url(address, hosts):
        raise SourceReadError("地址不属于配置的官方域名")
    if urlsplit(address).path.rstrip("/").endswith((".xml", "/feed", "/rss")):
        headers = {"User-Agent": "Mozilla/5.0 (compatible; ForeignTradeNewsHunter/1.0)",
                   "Accept": "application/rss+xml, application/atom+xml, application/json, text/xml, */*"}
    else:
        headers = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip",
                   "Accept": "text/html,application/xml,application/rss+xml,application/pdf,*/*;q=0.5"}
    request = Request(address, headers=headers)
    with build_opener(SourceRedirect(hosts)).open(request, timeout=timeout) as response:
        kind = response.headers.get_content_type()
        limit = MAX_PDF if pdf and (kind == "application/pdf" or urlsplit(address).path.lower().endswith(".pdf")) else MAX_DOCUMENT
        raw = read_bounded(response, limit)
        charset = response.headers.get_content_charset()
    if raw.startswith(b"%PDF-"):
        if not pdf:
            raise SourceReadError("原文是 PDF，未配置文字核验")
        return pdf_text(raw, ocr)
    text = decode_document(raw, charset)
    if len(text.strip()) < 140:
        raise SourceReadError("响应内容为空或过短")
    return text


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.lines: list[str] = []
        self.headings: list[str] = []
        self.headlines: list[str] = []
        self.page_title = ""
        self.anchor = None
        self.label: list[str] = []
        self.line: list[str] = []
        self.heading_tag = None
        self.heading: list[str] = []
        self.hidden = None

    def flush(self) -> None:
        if content := plain(" ".join(self.line)):
            self.lines.append(content)
        self.line.clear()

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in HIDDEN:
            self.hidden = tag
            return
        fields = dict(attrs)
        if tag == "a":
            self.anchor = fields.get("href") or ""
            self.label = [fields.get("title") or ""]
        if tag in BLOCK:
            self.flush()
        if tag in {"title", "h1", "h2", "h3"}:
            self.heading_tag = tag
            self.heading.clear()

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
            return
        if tag == "a" and self.anchor is not None:
            self.links.append((self.anchor, plain(" ".join(self.label))))
            self.anchor = None
        if tag in BLOCK:
            self.flush()
        if tag == self.heading_tag:
            text = plain(" ".join(self.heading))
            if tag == "title":
                self.page_title = text
            elif text:
                self.headings.append(text)
                if tag == "h1":
                    self.headlines.append(text)
            self.heading_tag = None

    def handle_data(self, data):
        if self.hidden:
            return
        if self.anchor is not None:
            self.label.append(data)
        if self.heading_tag:
            self.heading.append(data)
        self.line.append(data)


def clean(raw: str) -> str:
    return plain(TAG.sub(" ", unescape(raw)))


def parsed_page(text: str) -> Page:
    page = Page()
    page.feed(text)
    page.flush()
    if len(text) < 3500 and re.search(r"(?i)noindex,\s*nofollow", text) and not page.headlines:
        raise SourceReadError("只返回访问验证页，未收到正文")
    if CHALLENGE.search(page.page_title) or any(CHALLENGE.search(title) for title in page.headings[:2]):
        raise SourceReadError("返回人机验证、拒绝访问或错误页")
    return page


def is_trade(source: LocalSource, title: str) -> bool:
    return bool(title and not EXCLUDE.search(title) and
                (source.terms and source.terms.search(title) or not source.strict_terms and relevant(title)))


def date_value(source: LocalSource, raw: str) -> date | datetime | None:
    value = clean(raw)
    if not value:
        return None

    if source.market == "hk":
        value = re.sub(r"\(星期.\)\s*(?=香港時間)", " ", value)
    # A local customs branch can publish a Republic of China year (115 = 2026).
    if source.market == "tw" and re.fullmatch(r"\d{3}-\d{2}-\d{2}", value):
        value = str(int(value[:3]) + 1911) + value[3:]

    def normalize(stamp: datetime) -> date | datetime:
        if stamp.tzinfo is None and source.zone:
            stamp = stamp.replace(tzinfo=source.zone)
        return stamp.astimezone(BEIJING) if stamp.tzinfo is not None else stamp.date()

    for candidate in (value, value.replace("Z", "+00:00")):
        # Compact strings are excluded because many catalogues contain document IDs.
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ].+", candidate):
            try:
                return normalize(datetime.fromisoformat(candidate))
            except ValueError:
                pass
    if stamp := parse_source_date(value):
        return stamp
    for localized, month in source.months.items():
        value = re.sub(r"(?<!\w)" + re.escape(localized) + r"\.?(?!\w)", f"{month:02}", value, flags=re.I)
    for fmt in source.formats:
        try:
            stamp = datetime.strptime(value, fmt)
        except ValueError:
            continue
        return normalize(stamp) if any(part in fmt for part in ("%H", "%I", "%z")) else stamp.date()
    if re.search(r"(?:\b(?:GMT|UTC)|[+-]\d{4})\b", value, re.I):
        try:
            return normalize(parsedate_to_datetime(value))
        except (ValueError, TypeError, OverflowError):
            pass
    return None


def captures(pattern: re.Pattern | None, text: str, name: str):
    if pattern is None:
        return
    for match in pattern.finditer(text):
        if name in match.re.groupindex:
            yield match[name]
        elif match.lastindex:
            yield match[1]
        else:
            yield match[0]


def make_candidate(source: LocalSource, index: str, href: str, title: str, stamp=None) -> Publication | None:
    href = unescape(href).strip()
    if source.url_template:
        href = source.url_template.format(url=href)
    if source.rewrite:
        pattern, replacement = source.rewrite
        href = pattern.sub(replacement, href)
    try:
        parts = urlsplit(urljoin(index, href))
        url = urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe="/%:@!$&'*+,;=-._~"),
                          quote(parts.query, safe="%=&+:/?@!$'*,;~-._"), ""))
    except (ValueError, UnicodeError):
        return None
    if not safe_url(url, source.hosts) or url == index:
        return None
    route = parts.path + ("?" + parts.query if parts.query else "")
    if not source.href.search(route) or parts.path.lower().endswith(".pdf") and not source.pdf:
        return None
    return Publication(clean(title), url, stamp)


def feed_items(source: LocalSource, index: str, text: str) -> list[Publication]:
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
        return []
    try:
        tree = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return []
    root = tree.tag.split("}")[-1] if isinstance(tree.tag, str) else ""
    if root not in {"rss", "feed", "RDF", "urlset"}:
        return []
    result = []
    for entry in tree.iter():
        kind = entry.tag.split("}")[-1]
        if kind not in {"item", "entry", "url"}:
            continue
        fields = {element.tag.split("}")[-1]: element for element in entry}

        def field(key):
            element = fields.get(key)
            return " ".join(element.itertext()) if element is not None else ""

        link = fields.get("link")
        href = ((link.get("href") or field("link")) if link is not None else field("loc")).strip()
        published = field("published") or field("pubDate") or field("date")
        if candidate := make_candidate(source, index, href, field("title"),
                                       date_value(source, published)):
            result.append(candidate)
    return result


def index_items(source: LocalSource, index: str, text: str) -> list[Publication]:
    if source.index_decode == "bom":
        results = []
        for row in json.loads(text)["data"]["search_results"]:
            if isinstance(row, dict) and isinstance(row.get("url"), str):
                item = make_candidate(source, index, row["url"], str(row.get("title") or ""),
                                      date_value(source, str(row.get("publish_date") or "")))
                if item:
                    results.append(item)
        return results
    if source.index_rows:
        if source.index_decode == "escaped_json":
            text = re.sub(r"\\u([0-9a-f]{4})", lambda match: chr(int(match[1], 16)), unescape(text), flags=re.I)
            text = text.replace('\\"', '"').replace('\\/', '/')
        result = []
        for row in source.index_rows.finditer(text):
            fields = row.groupdict()
            if candidate := make_candidate(source, index, fields["url"], fields.get("title") or "",
                                           date_value(source, fields.get("date") or "")):
                result.append(candidate)
        return result
    if items := feed_items(source, index, text):
        return items
    page = parsed_page(text)
    if not page.links:
        return []
    return [item for href, title in page.links if (item := make_candidate(source, index, href, title))]


def check_body(mode: str, text: str, title: str) -> None:
    """Require substantive text, not a long menu around a headline."""
    if mode == "transcript":
        match = re.search(r'<div\b[^>]*id="transcript-control-[^"]+"[^>]*>(.*?)</div>', text, re.I | re.S)
        paragraphs = [match[1]] if match else []
    elif mode == "release":
        match = re.search(r'<span\b[^>]*id="pressrelease"[^>]*>(.*?)</span>', text, re.I | re.S)
        paragraphs = [match[1]] if match else []
    elif mode == "paragraphs":
        paragraphs = re.findall(r"<p\b[^>]*>(.*?)</p\s*>", text, re.S | re.I)
    else:
        raise SourceReadError("未知正文核验方式")
    distinct = set()
    for chunk in paragraphs:
        if re.search(r"<(?:script|style|nav|footer)\b", chunk, re.I):
            continue
        line = title_key(clean(chunk))
        if len(line) >= 38 and line != title_key(title):
            distinct.add(line)
    if sum(map(len, distinct)) < 115:
        raise SourceReadError("原文缺少可核对的正文段落")


def verify(source: LocalSource, candidate: Publication) -> Publication:
    text = fetch(candidate.url, source.hosts, source.pdf, source.timeout, ocr=source.ocr_pdf)
    page = parsed_page(text)
    metadata = PublicationMetadata()
    metadata.feed(text)
    titles = [clean(value) for value in captures(source.title_regex, text, "title")]
    titles += page.headlines + [plain(value) for value in metadata.titles] + [page.page_title]
    title = next((title for title in titles if len(title_key(title)) >= 8 and is_trade(source, title)), "")
    if not title and candidate.title and is_trade(source, candidate.title):
        # Index title is useful only if independently present in the exact original.
        normalized = title_key(candidate.title)
        if len(normalized) >= 8 and any(normalized in title_key(value) for value in titles + page.headings + page.lines):
            title = candidate.title
    if not title:
        raise SourceReadError("原文缺少可核对的外贸标题")
    body = title_key(" ".join(page.lines))
    if len(body) < max(120, len(title_key(title)) + 65):
        raise SourceReadError("原文缺少可读取的正文")
    if source.article_body:
        check_body(source.article_body, text, title)
    raw_dates = list(captures(source.date_regex, text, "date"))
    times = {stamp for value in raw_dates if (stamp := date_value(source, value)) is not None}
    if not times and source.metadata_date:
        # Sidebar cards often have their own <time class="entry-date">.
        # Prefer page-level publication metadata; never break a tie between conflicting dates.
        for values in (metadata.published, ARTICLE_TIME.findall(text)):
            times = {stamp for value in values if (stamp := date_value(source, value)) is not None}
            if times:
                break
    if not times and source.date_from_index and candidate.published:
        times = {candidate.published}
    precise = {stamp for stamp in times if isinstance(stamp, datetime)}
    local = {stamp for stamp in times if not isinstance(stamp, datetime)}
    exact = next(iter(precise), None)
    if len(precise) == 1 and len(local) <= 1 and all(abs((exact.date() - day).days) <= 1 for day in local):
        published = exact
    elif not precise and len(local) == 1:
        published = local.pop()
    else:
        raise SourceReadError("原文发布日期缺失或相互冲突")
    if source.url_date:
        path = urlsplit(candidate.url).path
        attached = {stamp for value in captures(source.url_date, path, "date")
                    if (stamp := date_value(source, value)) is not None}
        if attached != {effective_day(published)}:
            raise SourceReadError("原文日期与附件日期不一致")
    attachment = ""
    if source.market == "sg" and urlsplit(candidate.url).hostname == "www.mpa.gov.sg":
        # The HTML landing page often consists only of a title and boilerplate.
        pdf_links = list(dict.fromkeys(urljoin(candidate.url, href) for href, _ in page.links
                         if re.search(r"\.pdf(?:\?|$)", href, re.I)))
        notice_id = re.search(r"PORT MARINE (NOTICE|CIRCULAR)\s+NO\.?\s*(\d+)\s+OF\s+(\d{4})", title, re.I)
        if notice_id:
            if len(pdf_links) != 1 or not safe_url(pdf_links[0], source.hosts):
                raise SourceReadError("原文公告附件缺失、地址不符或有多个附件待核")
            attachment = pdf_links[0]
            document = fetch(attachment, source.hosts, True, source.timeout)
            if title_key(notice_id[0]) not in title_key(document[:1300]) or len(title_key(document)) < 180:
                raise SourceReadError("原文 PDF 公告编号或内容无法核对")
            day = effective_day(published)
            dates = re.findall(r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+20\d\d\b", document[:480])
            if not any(date_value(source, raw) == day for raw in dates):
                raise SourceReadError("原文 PDF 日期与目录不符或无法核对")
    return Publication(title, candidate.url, published, attachment)


def effective_day(value: date | datetime) -> date:
    return value.date() if isinstance(value, datetime) else value


def formatted_indexes(source: LocalSource, window: date) -> list[str]:
    return [template.format(year=window.strftime("%Y"), month=window.strftime("%m"),
                            day=window.strftime("%d"), date=window.isoformat())
            for template in source.index]


def scan_source(source: LocalSource, market, window: date) -> SourceResult:
    indexes = formatted_indexes(source, window)
    issues = []
    candidates = {}
    readable = 0
    dated = set()
    # Allow calendar-day differences across time zones, never infer a corrected year.
    reference_day = max(window, datetime.now(BEIJING).date())
    for address in indexes:
        try:
            items = index_items(source, address, fetch(address, source.hosts, timeout=source.timeout))
        except (OSError, ValueError, HTTPException, EOFError, KeyError, TypeError) as error:
            issues.append(f"目录 {reason(error)}")
            continue
        if not items:
            issues.append("目录可访问，但未提取到公告链接")
            continue
        readable += 1
        for item in items:
            if item.published and (effective_day(item.published) - reference_day).days > 1:
                issues.append("目录发布日期异常，未计入日期覆盖")
                continue
            old = candidates.get(item.url)
            if old is None or (not old.title and item.title) or (old.published is None and item.published is not None):
                candidates[item.url] = item
            if item.published:
                dated.add(effective_day(item.published))

    def priority(item):
        if item.published:
            return (0 if effective_day(item.published) == window else 1,
                    abs((effective_day(item.published) - window).days))
        return (2, 0) if is_trade(source, item.title) else (3, 0)

    selected = sorted((item for item in candidates.values()
                       if (is_trade(source, item.title) or (not source.article_body and
                                                           (not item.title or len(title_key(item.title)) < 12)))
                       and (item.published is None or abs((effective_day(item.published) - window).days) <= 1)),
                      key=priority)
    notices = []
    examined = 0
    published_days = set()
    failures = []
    rejected = []
    for item in selected[:source.limit]:
        try:
            original = verify(source, item)
        except (OSError, ValueError, HTTPException, EOFError) as error:
            failures.append(reason(error))
            rejected.append({"url": item.url, "reason": reason(error)})
            continue
        stamp = original.published
        day = effective_day(stamp)
        if (day - reference_day).days > 1:
            failures.append("原文发布日期异常，未计入日期覆盖")
            continue
        examined += 1
        published_days.add(day)
        if day == window:
            precise = isinstance(stamp, datetime)
            notices.append({
                "market_id": market.id, "market": market.name, "region": market.region,
                "title": original.title, "url": original.url, "published": stamp.isoformat(),
                "publication_precision": "timestamp" if precise else "local_day", "source_date": day.isoformat(),
                "source_name": source.name, "attachment_url": original.attachment_url,
            })
    days = dated | published_days
    spans = bool(days and min(days) <= window <= max(days))
    if len(selected) > source.limit:
        if any(not item.published for item in selected[source.limit:]):
            issues.append("日期未知的候选超过本轮原文核查上限")
        if any(item.published and effective_day(item.published) == window for item in selected[source.limit:]):
            issues.append("当日目录还有候选原文未核")
    if not notices and readable:
        if selected and not examined:
            issues.append("已找到目录，但候选原文未通过核验")
        elif not spans:
            issues.append("目录或已核原文的日期未覆盖所选日")
    for message in dict.fromkeys(failures):
        issues.append(message if message.startswith("原文") else f"原文 {message}")
    reached = bool(notices or spans)
    detail = {
        "name": source.name, "index": indexes[0], "readable": bool(readable),
        "covered": reached, "links": len(candidates), "verified_originals": examined,
        "date_from": min(days).isoformat() if days else "", "date_to": max(days).isoformat() if days else "",
        "matched": len(notices), "issues": list(dict.fromkeys(issues)),
        "selected": len(selected), "attempted": min(len(selected), source.limit),
        "rejected": rejected, "verified_days": sorted(d.isoformat() for d in published_days),
        "indexes": indexes,
    }
    return SourceResult(notices, detail)
