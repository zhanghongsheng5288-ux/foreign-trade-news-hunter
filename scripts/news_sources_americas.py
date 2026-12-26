"""Direct, dated official trade sources for three American markets."""
from __future__ import annotations

from news_diagnostics import archive, trace

from news_http import read_bounded

from datetime import date, datetime
from html import unescape
from html.parser import HTMLParser
import re
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree
from zoneinfo import ZoneInfo


BEIJING = ZoneInfo("Asia/Shanghai")
BUENOS_AIRES = ZoneInfo("America/Argentina/Buenos_Aires")
GOVINFO = "https://www.govinfo.gov"
CBSA = "https://www.cbsa-asfc.gc.ca"
ARGENTINA = "https://www.argentina.gob.ar"

US_DOCUMENT = re.compile(r"\b\d{4}-\d{4,6}\b")
US_RELEVANCE = re.compile(
    r"section\s+(?:301|232)|antidumping|anti-dumping|countervailing dut|"
    r"tariff|export controls?|import restrictions?|customs (?:duty|duties|entry)", re.I
)
US_AGENCIES = re.compile(
    r"trade representative|international trade administration|"
    r"bureau of industry and security|customs and border protection", re.I
)
US_301_TARGET = re.compile(r"\bsection 301 investigation of acts, policies, and practices of (.*?) relating to\b", re.I)
US_301_MARKETS = {
    "bangladesh": ["bd"], "cambodia": ["kh"], "european union": ["de", "es", "fr", "it", "nl", "pl"],
    "india": ["in"], "indonesia": ["id"], "japan": ["jp"], "korea": ["kr"], "malaysia": ["my"],
    "singapore": ["sg"], "taiwan": ["tw"], "thailand": ["th"], "vietnam": ["vn"],
}
CA_PATH = re.compile(r"/publications/cn-ad/cn\d{2}-\d{2,3}-eng\.html")
AR_PATH = re.compile(r"/(?:noticias/[^/\s]+|node/\d+)")
AR_TRADE = re.compile(
    r"\b(?:djve|exporta[\wó]+|importa[\wó]+|aduaner[\w]+|arancel[\w]+|comercio exterior)\b|"
    r"\bcuotas?\s+\d+.*\b(?:ue|uni[oó]n europea|mercosur)\b", re.I
)
ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
ANCHOR = re.compile(r"<a\b[^>]*\bhref\s*=\s*(['\"])([^'\"\s<>]+)\1[^>]*>(.*?)</a>", re.I | re.S)
TIME = re.compile(r"<time\b[^>]*\bdatetime\s*=\s*(['\"])([^'\"]+)\1", re.I)
HEADING = re.compile(r"<h[1-4]\b[^>]*>(.*?)</h[1-4]>", re.I | re.S)
MARKUP = re.compile(r"<[^>]+>")


class OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urlsplit(newurl)
        if destination.scheme != "https" or destination.netloc != urlsplit(req.full_url).netloc:
            raise ValueError("官方来源跳转到其他站点")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_official(url: str, limit: int = 1_400_000) -> bytes:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    with build_opener(OfficialRedirect()).open(request, timeout=10) as response:
        content = read_bounded(response, limit)
    if not content or len(content) > limit:
        raise ValueError("官方来源数据为空或超出读取上限")
    return content


def plain(html: str) -> str:
    return " ".join(unescape(MARKUP.sub(" ", html)).split())


class ArticleMetadata(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fields: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            fields = dict(attrs)
            label = (fields.get("property") or fields.get("name") or "").lower()
            value = fields.get("content")
            if label and value:
                self.fields[label] = value


def metadata(html: str) -> dict[str, str]:
    parser = ArticleMetadata()
    parser.feed(html)
    return parser.fields


def notice(market, country_day: date, title: str, url: str, published: datetime | None = None) -> dict:
    return {"market_id": market.id, "market": market.name, "region": market.region,
            "title": title, "url": url,
            "published": published.isoformat() if published else country_day.isoformat(),
            "source_date": country_day.isoformat(),
            "publication_precision": "timestamp" if published else "local_day"}


def federal_register(market, window: date) -> tuple[list[dict], bool, int]:
    archive = f"{GOVINFO}/bulkdata/FR/{window:%Y/%m}/FR-{window.isoformat()}.xml"
    try:
        content = read_official(archive, limit=12_000_000)
    except HTTPError as error:
        if error.code == 404 and window.weekday() >= 5:
            return [], False, 0
        raise
    if b"<!ENTITY" in content.upper():
        raise ValueError("联邦公报 XML 含不支持的声明")
    issue = ElementTree.fromstring(content)
    issue_date = datetime.strptime(issue.findtext("DATE", "").strip(), "%A, %B %d, %Y").date()
    if issue.tag != "FEDREG" or issue_date != window:
        raise ValueError("联邦公报期号日期不一致")
    records = {}
    for tag in ("RULE", "PRORULE", "NOTICE"):
        for article in issue.iter(tag):
            preamble = article.find("PREAMB")
            if preamble is None:
                continue
            agency = " ".join(" ".join(element.itertext()).strip()
                              for element in preamble.findall("AGENCY") + preamble.findall("AGY/P"))
            subject = " ".join(preamble.findtext("SUBJECT", "").split())
            number = US_DOCUMENT.search(article.findtext("FRDOC", ""))
            if number and US_AGENCIES.search(agency) and US_RELEVANCE.search(subject):
                records[number[0]] = subject
    rows = sorted(records.items(), key=lambda entry: (not re.search(r"\bChina\b", entry[1], re.I), entry[0]))
    results = []
    for document_id, title in rows:
        url = f"{GOVINFO}/content/pkg/FR-{window.isoformat()}/pdf/{document_id}.pdf"
        record = notice(market, issue_date, title, url)
        target = US_301_TARGET.search(title)
        if target and (affected := US_301_MARKETS.get(target[1].casefold().removeprefix("the "))):
            record["affected_market_ids"] = affected
        results.append(record)
    return results, True, 0


def canada_notices(market, window: date) -> tuple[list[dict], bool, int]:
    index = read_official(f"{CBSA}/publications/cn-ad/menu-eng.html").decode("utf-8")
    dated = []
    for row in ROW.findall(index):
        time = TIME.search(row)
        link = next((link for _, link, _ in ANCHOR.findall(row) if CA_PATH.fullmatch(link)), "")
        if time and link and re.fullmatch(r"\d{4}-\d{2}-\d{2}", time[2]):
            dated.append((time[2], link))
    if not dated:
        raise ValueError("加拿大海关公告目录没有带日期的记录")
    if not archive(f"{CBSA}/publications/cn-ad/menu-eng.html", {d for d, _ in dated}, window.isoformat()):
        return [], False, 1
    results = []
    unresolved = 0
    for updated, path in dated:
        if updated != window.isoformat():
            continue
        url = urljoin(CBSA, path)
        try:
            html = read_official(url).decode("utf-8")
            fields = metadata(html)
            issued = fields.get("dcterms.issued")
            if issued and issued != updated:
                trace(url, "签发日与目录更新日不同", stage="原文")
                unresolved += 1
                continue
            if not issued or issued not in [entry[1] for entry in TIME.findall(html)]:
                trace(url, "签发日期与正文日期未互证", stage="原文")
                unresolved += 1
                continue
            title = next((plain(value) for value in HEADING.findall(html) if
                          re.match(r"Customs Notice\s+\d{2}-\d{2,3}\b", plain(value))), "")
            if not title or len(plain(html)) < 450:
                trace(url, "海关通告标题或正文过短", stage="原文")
                unresolved += 1
                continue
            results.append(notice(market, window, title, url))
        except (OSError, ValueError) as error:
            trace(url, error, stage="原文")
            unresolved += 1
    return results, True, unresolved


def argentina_news(market, window: date) -> tuple[list[dict], bool, int]:
    index_paths = ["/economia/agricultura", "/economia/agricultura/noticias", "/economia/noticias"]
    result = {}
    checked = False
    unresolved = 0
    inspected: set[str] = set()
    for path in index_paths:
        try:
            index = read_official(urljoin(ARGENTINA, path)).decode("utf-8")
        except (OSError, ValueError) as error:
            trace(urljoin(ARGENTINA, path), error)
            unresolved += 1
            continue
        entries = []
        for _, local, markup in ANCHOR.findall(index):
            time = TIME.search(markup)
            if not time or not AR_PATH.fullmatch(local):
                continue
            try:
                local_stamp = datetime.fromisoformat(time[2])
                if local_stamp.utcoffset() is None:
                    local_stamp = local_stamp.replace(tzinfo=BUENOS_AIRES)
            except ValueError:
                continue
            entries.append((local_stamp.astimezone(BEIJING), local, plain(HEADING.search(markup)[1])
                            if HEADING.search(markup) else plain(markup)))
        if not entries:
            trace(urljoin(ARGENTINA, path), "未识别带日期的文章")
            unresolved += 1
            continue
        days = {stamp.date() for stamp, _, _ in entries}
        if archive(urljoin(ARGENTINA, path), days, window):
            checked = True
        else:
            unresolved += 1
        for stamp, local, title in entries:
            if local in inspected or stamp.date() != window or not AR_TRADE.search(title):
                continue
            inspected.add(local)
            if len(inspected) > 12:
                unresolved += 1
                break
            url = urljoin(ARGENTINA, local)
            try:
                html = read_official(url).decode("utf-8")
                fields = metadata(html)
                raw_date = fields.get("article:published_time", "")
                date_value = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                if date_value.utcoffset() is None or date_value.astimezone(BEIJING).date() != window:
                    unresolved += 1
                    continue
                if not any(plain(heading) == title for heading in HEADING.findall(html)) or len(plain(html)) < 450:
                    unresolved += 1
                    continue
                published = date_value.astimezone(BEIJING)
                result[url] = notice(market, date_value.astimezone(BUENOS_AIRES).date(), title, url, published)
            except (OSError, ValueError):
                unresolved += 1
    return list(result.values()), checked, unresolved


def discover_local_notices(market, window: date) -> tuple[list[dict], bool, int]:
    """Return verified notices and whether an official dated source was read."""
    collector = {"us": federal_register, "ca": canada_notices, "ar": argentina_news}.get(market.id)
    if collector is None:
        return [], False, 0
    try:
        return collector(market, window)
    except (OSError, ValueError, ElementTree.ParseError) as error:
        trace({"ca": f"{CBSA}/publications/cn-ad/menu-eng.html",
               "us": f"{GOVINFO}/bulkdata/FR/{window:%Y/%m}/FR-{window.isoformat()}.xml",
               "ar": ARGENTINA + "/economia"}[market.id], error)
        return [], False, 1
