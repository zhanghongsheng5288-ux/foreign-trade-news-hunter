#!/usr/bin/env python3
"""外贸新闻猎手：首批来源的低成本增量发现器。

只负责发现“新增/变化候选”，不负责发布新闻。正式交付仍须经过
日期、原始来源、跨境货物贸易相关性、因果和合规终审。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
from news_http import read_bounded
import os
import tempfile
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


BEIJING = ZoneInfo("Asia/Shanghai")
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = Path.home() / "外贸新闻猎手"
DEFAULT_CONFIG = SCRIPT_DIR / "incremental_sources.json"
DEFAULT_STATE = PROJECT_DIR / "06_运行状态" / "增量监测状态.json"
DEFAULT_QUEUE = PROJECT_DIR / "06_运行状态" / "增量候选队列.jsonl"
DEFAULT_METRICS = PROJECT_DIR / "06_运行状态" / "增量监测试跑指标.csv"
USER_AGENT = "ForeignTradeNewsHunter/1.0 (+incremental metadata monitor)"


@dataclass
class Item:
    title: str
    url: str
    published_at: str = ""
    summary: str = ""

    @property
    def fingerprint(self) -> str:
        normalized = json.dumps([
            " ".join(self.title.casefold().split()), self.url.strip(),
            self.published_at.strip(), " ".join(self.summary.split())
        ], ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class LinkCollector(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.current_href = ""
        self.current_text: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        attributes = dict(attrs)
        href = attributes.get("href") or ""
        if href:
            self.current_href = urllib.parse.urljoin(self.base_url, href)
            self.current_text = []

    def handle_data(self, data: str) -> None:
        if self.current_href:
            self.current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self.current_href:
            title = " ".join("".join(self.current_text).split())
            if title:
                self.links.append((title, self.current_href))
            self.current_href = ""
            self.current_text = []


def now_beijing() -> str:
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    temporary.replace(path)


def fetch(source: dict[str, Any], prior: dict[str, Any]) -> tuple[bytes, dict[str, str], int]:
    headers = {"User-Agent": USER_AGENT, "Accept": source.get("accept", "*/*")}
    if prior.get("etag"):
        headers["If-None-Match"] = prior["etag"]
    if prior.get("last_modified"):
        headers["If-Modified-Since"] = prior["last_modified"]
    request = urllib.request.Request(source["url"], headers=headers)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=source.get("timeout_seconds", 20)) as response:
            body = read_bounded(response, source.get("max_bytes", 2_000_000))
            if len(body) > source.get("max_bytes", 2_000_000):
                raise ValueError("response_too_large")
            response_headers = {
                "etag": response.headers.get("ETag", ""),
                "last_modified": response.headers.get("Last-Modified", ""),
                "content_type": response.headers.get("Content-Type", ""),
            }
            return body, response_headers, round((time.monotonic() - started) * 1000)
    except urllib.error.HTTPError as error:
        if error.code == 304:
            return b"", {"not_modified": "true"}, round((time.monotonic() - started) * 1000)
        raise


def text_of(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def parse_atom(body: bytes) -> list[Item]:
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", body, re.I):
        raise ValueError("unsupported_xml_declaration")
    root = ET.fromstring(body)
    items: list[Item] = []
    for entry in root.findall("{*}entry"):
        link = ""
        for candidate in entry.findall("{*}link"):
            if candidate.attrib.get("rel", "alternate") == "alternate":
                link = candidate.attrib.get("href", "")
                if link:
                    break
        items.append(
            Item(
                title=text_of(entry.find("{*}title")),
                url=link,
                published_at=text_of(entry.find("{*}updated")) or text_of(entry.find("{*}published")),
                summary=text_of(entry.find("{*}summary")),
            )
        )
    return [item for item in items if item.title and item.url]


def parse_rss(body: bytes) -> list[Item]:
    """Parse RSS 2.x/RDF feeds, with an Atom fallback for XML endpoints."""
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", body, re.I):
        raise ValueError("unsupported_xml_declaration")
    root = ET.fromstring(body)
    entries = root.findall(".//{*}item")
    if not entries and root.findall("{*}entry"):
        return parse_atom(body)

    items: list[Item] = []
    for entry in entries:
        link = text_of(entry.find("{*}link")) or text_of(entry.find("{*}guid"))
        items.append(
            Item(
                title=text_of(entry.find("{*}title")),
                url=link,
                published_at=(
                    text_of(entry.find("{*}pubDate"))
                    or text_of(entry.find("{*}date"))
                    or text_of(entry.find("{*}updated"))
                ),
                summary=(
                    text_of(entry.find("{*}description"))
                    or text_of(entry.find("{*}summary"))
                    or text_of(entry.find("{*}encoded"))
                ),
            )
        )
    return [item for item in items if item.title and item.url]


def dotted_get(payload: dict[str, Any], path: str) -> Any:
    current: Any = payload
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def parse_json_api(body: bytes, source: dict[str, Any]) -> list[Item]:
    payload = json.loads(body.decode("utf-8"))
    rows = dotted_get(payload, source.get("items_path", "results")) or []
    mapping = source.get("fields", {})
    items: list[Item] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        items.append(
            Item(
                title=str(row.get(mapping.get("title", "title"), "")),
                url=str(row.get(mapping.get("url", "html_url"), "")),
                published_at=str(row.get(mapping.get("published_at", "publication_date"), "")),
                summary=str(row.get(mapping.get("summary", "abstract"), "") or ""),
            )
        )
    return [item for item in items if item.title and item.url]


def parse_html_links(body: bytes, source: dict[str, Any]) -> list[Item]:
    text = body.decode(source.get("encoding", "utf-8"), errors="replace")
    collector = LinkCollector(source["url"])
    collector.feed(text)
    include = re.compile(source.get("include_url_regex", r"."), re.I)
    exclude = re.compile(source.get("exclude_title_regex", r"$^"), re.I)
    seen: set[str] = set()
    items: list[Item] = []
    for title, url in collector.links:
        canonical = url.split("#", 1)[0]
        if canonical in seen or not include.search(canonical) or exclude.search(title):
            continue
        seen.add(canonical)
        items.append(Item(title=title, url=canonical))
        if len(items) >= source.get("max_items", 80):
            break
    return items


def parse_items(body: bytes, source: dict[str, Any]) -> list[Item]:
    parser = source["parser"]
    if parser == "atom":
        return parse_atom(body)
    if parser == "rss":
        return parse_rss(body)
    if parser == "json_api":
        return parse_json_api(body, source)
    if parser == "html_links":
        return parse_html_links(body, source)
    raise ValueError(f"unsupported_parser:{parser}")


def keyword_hits(item: Item, keywords: list[str]) -> list[str]:
    haystack = f"{item.title} {item.summary}".lower()
    return [keyword for keyword in keywords if keyword.lower() in haystack]


def validate_config(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    sources = config.get("sources")
    if not isinstance(sources, list) or not sources:
        return ["sources必须是非空列表"]
    ids: set[str] = set()
    for index, source in enumerate(sources, start=1):
        prefix = f"sources[{index}]"
        for key in ("id", "name", "url", "parser"):
            if not source.get(key):
                errors.append(f"{prefix}缺少{key}")
        if source.get("id") in ids:
            errors.append(f"{prefix}的id重复")
        ids.add(source.get("id"))
        if source.get("parser") not in {"atom", "rss", "json_api", "html_links"}:
            errors.append(f"{prefix}的parser不受支持")
        if not str(source.get("url", "")).startswith("https://"):
            errors.append(f"{prefix}必须使用https")
    return errors


def append_queue(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Persist the queue before advancing the checkpoint. A retry after a failed
    # checkpoint must leave both old triage decisions and new records intact.
    wanted = {(r["source_id"], r["fingerprint"]): r for r in rows}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                         delete=False) as out:
            temporary = Path(out.name)
            if path.exists():
                with path.open(encoding="utf-8") as previous:
                    for line in previous:
                        if line.strip():
                            prior = json.loads(line)
                            wanted.pop((prior.get("source_id"), prior.get("fingerprint")), None)
                        out.write(line.rstrip("\n") + "\n")
            for row in wanted.values():
                out.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            out.flush()
            os.fsync(out.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def append_metrics(path: Path, summary: dict[str, Any]) -> None:
    fields = [
        "checked_at",
        "sources_attempted",
        "sources_succeeded",
        "sources_deferred_to_agent_fetch",
        "sources_failed",
        "new_items",
        "review_candidates",
        "browser_tabs_opened",
        "duration_ms",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        writer.writerow(summary)


def run(
    config_path: Path,
    state_path: Path,
    queue_path: Path,
    metrics_path: Path,
    selected: set[str],
    no_write: bool,
) -> int:
    run_started = time.monotonic()
    config = load_json(config_path, {})
    errors = validate_config(config)
    if errors:
        for error in errors:
            print(f"CONFIG_ERROR {error}", file=sys.stderr)
        return 2

    state = load_json(state_path, {"version": 1, "sources": {}, "runs": []})
    checked_at = now_beijing()
    run_summary: dict[str, Any] = {
        "checked_at": checked_at,
        "sources_attempted": 0,
        "sources_succeeded": 0,
        "sources_failed": 0,
        "sources_deferred_to_agent_fetch": 0,
        "new_items": 0,
        "review_candidates": 0,
        "browser_tabs_opened": 0,
        "details": [],
    }
    queue_rows: list[dict[str, Any]] = []
    global_keywords = config.get("high_risk_keywords", [])

    for source in config["sources"]:
        if selected and source["id"] not in selected:
            continue
        run_summary["sources_attempted"] += 1
        prior = state.setdefault("sources", {}).setdefault(source["id"], {})
        detail = {"id": source["id"], "name": source["name"], "status": "unknown"}
        if source.get("transport", "direct_http") == "agent_web":
            prior.update(
                {
                    "url": source["url"],
                    "transport": "agent_web",
                    "last_checked_at": checked_at,
                    "last_status": "awaiting_agent_fetch",
                    "reason": source.get("transport_reason", "direct_http_unavailable"),
                }
            )
            detail.update(
                {
                    "status": "awaiting_agent_fetch",
                    "reason": source.get("transport_reason", "direct_http_unavailable"),
                }
            )
            run_summary["sources_deferred_to_agent_fetch"] += 1
            run_summary["details"].append(detail)
            continue
        try:
            body, headers, elapsed_ms = fetch(source, prior)
            detail["elapsed_ms"] = elapsed_ms
            if headers.get("not_modified") == "true":
                detail.update({"status": "not_modified", "items": 0, "new_items": 0})
                prior["last_checked_at"] = checked_at
                prior["last_status"] = "not_modified"
                run_summary["sources_succeeded"] += 1
                run_summary["details"].append(detail)
                continue

            items = parse_items(body, source)
            current_hash = hashlib.sha256(body).hexdigest()
            previous_order = prior.get("seen_fingerprints", [])
            previous_seen = set(previous_order)
            items = list({item.fingerprint: item for item in items}.values())
            current_fingerprints = [item.fingerprint for item in items]
            is_bootstrap = not prior.get("bootstrapped_at")
            new_items = [] if is_bootstrap else [item for item in items if item.fingerprint not in previous_seen]
            source_keywords = list(dict.fromkeys(global_keywords + source.get("keywords", [])))

            for item in new_items:
                hits = keyword_hits(item, source_keywords)
                row = {
                    "discovered_at": checked_at,
                    "source_id": source["id"],
                    "source_name": source["name"],
                    "market": source.get("market", ""),
                    "title": item.title,
                    "url": item.url,
                    "published_at_raw": item.published_at,
                    "fingerprint": item.fingerprint,
                    "trigger_keywords": hits,
                    "status": "needs_metadata_triage" if hits else "low_priority_new_item",
                    "publication_decision": "not_reviewed_not_publishable",
                }
                queue_rows.append(row)
                if hits:
                    run_summary["review_candidates"] += 1

            prior.update(
                {
                    "url": source["url"],
                    "parser": source["parser"],
                    "last_checked_at": checked_at,
                    "last_success_at": checked_at,
                    "last_status": "bootstrap" if is_bootstrap else "ok",
                    "last_item_count": len(items),
                    "last_content_hash": current_hash,
                    "etag": headers.get("etag", ""),
                    "last_modified": headers.get("last_modified", ""),
                    "seen_fingerprints": list(dict.fromkeys(current_fingerprints + previous_order))[:500],
                }
            )
            if is_bootstrap:
                prior["bootstrapped_at"] = checked_at
            detail.update(
                {
                    "status": "bootstrap" if is_bootstrap else "ok",
                    "items": len(items),
                    "new_items": len(new_items),
                    "review_candidates": sum(1 for item in new_items if keyword_hits(item, source_keywords)),
                }
            )
            run_summary["new_items"] += len(new_items)
            run_summary["sources_succeeded"] += 1
        except Exception as error:  # 每个来源隔离失败，继续检查其余来源
            prior.update({"last_checked_at": checked_at, "last_status": "error", "last_error": str(error)[:500]})
            detail.update({"status": "error", "error": str(error)[:500]})
            run_summary["sources_failed"] += 1
        run_summary["details"].append(detail)

    run_summary["duration_ms"] = round((time.monotonic() - run_started) * 1000)
    state["last_run"] = run_summary
    state.setdefault("runs", []).append(run_summary)
    state["runs"] = state["runs"][-100:]
    if not no_write:
        append_queue(queue_path, queue_rows)
        save_json(state_path, state)
        append_metrics(metrics_path, run_summary)
    print(json.dumps(run_summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if run_summary["sources_failed"] == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="外贸新闻猎手首批来源增量发现器")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--metrics", type=Path, default=DEFAULT_METRICS)
    parser.add_argument("--source", action="append", default=[], help="只运行指定source id，可重复")
    parser.add_argument("--validate-config", action="store_true")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()
    if args.validate_config:
        errors = validate_config(load_json(args.config, {}))
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 2
        print("config_ok")
        return 0
    return run(args.config, args.state, args.queue, args.metrics, set(args.source), args.no_write)


if __name__ == "__main__":
    raise SystemExit(main())
