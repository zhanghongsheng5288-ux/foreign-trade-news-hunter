#!/usr/bin/env python3
"""摄入由非UI代理获取的轻量元数据快照，并在本地完成指纹去重。

本程序不联网、不验证正文，也不发布新闻。它只把无法由当前主机直连的
官方来源，转换成可复用的本地增量状态和候选队列。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

import incremental_monitor as monitor


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = Path.home() / "外贸新闻猎手"
DEFAULT_CONFIG = SCRIPT_DIR / "incremental_sources.json"
DEFAULT_SNAPSHOT = PROJECT_DIR / "06_运行状态" / "代理增量快照.json"
DEFAULT_STATE = PROJECT_DIR / "06_运行状态" / "增量监测状态.json"
DEFAULT_QUEUE = PROJECT_DIR / "06_运行状态" / "增量候选队列.jsonl"
DEFAULT_METRICS = PROJECT_DIR / "06_运行状态" / "代理快照摄入指标.csv"


def snapshot_hash(items: list[monitor.Item]) -> str:
    payload = [
        {
            "title": item.title,
            "url": item.url,
            "published_at": item.published_at,
            "summary": item.summary,
        }
        for item in items
    ]
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def snapshot_identity(snapshot: dict[str, Any]) -> str:
    payload = {
        "checked_at": snapshot.get("checked_at", ""),
        "browser_tabs_opened": snapshot.get("browser_tabs_opened", 0),
        "sources": snapshot.get("sources", []),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_snapshot(snapshot: dict[str, Any], config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    rows = snapshot.get("sources")
    if not isinstance(rows, list) or not rows:
        return ["sources必须是非空列表"]
    allowed = {
        source["id"]
        for source in config.get("sources", [])
        if source.get("transport") == "agent_web"
    }
    seen: set[str] = set()
    for index, row in enumerate(rows, start=1):
        prefix = f"sources[{index}]"
        source_id = row.get("id")
        if source_id not in allowed:
            errors.append(f"{prefix}不是配置中的agent_web来源")
        if source_id in seen:
            errors.append(f"{prefix}的id重复")
        seen.add(source_id)
        if not isinstance(row.get("items"), list):
            errors.append(f"{prefix}.items必须是列表")
            continue
        if len(row["items"]) > 80:
            errors.append(f"{prefix}.items超过80条上限")
        for item_index, item in enumerate(row["items"], start=1):
            if not isinstance(item, dict) or not item.get("title") or not item.get("url"):
                errors.append(f"{prefix}.items[{item_index}]缺少title或url")
            elif not str(item["url"]).startswith("https://"):
                errors.append(f"{prefix}.items[{item_index}].url必须使用https")
    return errors


def append_metrics(path: Path, summary: dict[str, Any]) -> None:
    fields = [
        "checked_at",
        "sources_attempted",
        "sources_succeeded",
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
    snapshot_path: Path,
    state_path: Path,
    queue_path: Path,
    metrics_path: Path,
    no_write: bool,
) -> int:
    started = time.monotonic()
    config = monitor.load_json(config_path, {})
    snapshot = monitor.load_json(snapshot_path, {})
    errors = monitor.validate_config(config) + validate_snapshot(snapshot, config)
    if errors:
        for error in errors:
            print(f"INPUT_ERROR {error}", file=sys.stderr)
        return 2

    source_config = {source["id"]: source for source in config["sources"]}
    state = monitor.load_json(state_path, {"version": 1, "sources": {}, "runs": []})
    checked_at = snapshot.get("checked_at") or monitor.now_beijing()
    identity = snapshot_identity(snapshot)
    if state.get("last_agent_snapshot_identity") == identity:
        summary = {
            "checked_at": checked_at,
            "duplicate_snapshot_skipped": True,
            "sources_attempted": 0,
            "sources_succeeded": 0,
            "sources_failed": 0,
            "new_items": 0,
            "review_candidates": 0,
            "browser_tabs_opened": int(snapshot.get("browser_tabs_opened", 0)),
            "duration_ms": round((time.monotonic() - started) * 1000),
            "details": [],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    global_keywords = config.get("high_risk_keywords", [])
    queue_rows: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "checked_at": checked_at,
        "sources_attempted": 0,
        "sources_succeeded": 0,
        "sources_failed": 0,
        "new_items": 0,
        "review_candidates": 0,
        "browser_tabs_opened": int(snapshot.get("browser_tabs_opened", 0)),
        "details": [],
    }

    for row in snapshot["sources"]:
        summary["sources_attempted"] += 1
        source = source_config[row["id"]]
        complete = bool(row.get("complete", False))
        items = [
            monitor.Item(
                title=str(item["title"]).strip(),
                url=str(item["url"]).strip(),
                published_at=str(item.get("published_at", "")).strip(),
                summary=str(item.get("summary", "")).strip(),
            )
            for item in row["items"]
        ]
        prior = state.setdefault("sources", {}).setdefault(row["id"], {})
        previous_order = prior.get("seen_fingerprints", [])
        previous_seen = set(previous_order)
        items = list({item.fingerprint: item for item in items}.values())
        current_fingerprints = [item.fingerprint for item in items]
        is_bootstrap = (
            not prior.get("agent_snapshot_bootstrapped_at")
            or (complete and not prior.get("agent_snapshot_complete", False))
        )
        new_items = [] if is_bootstrap else [
            item for item in items if item.fingerprint not in previous_seen
        ]
        keywords = list(dict.fromkeys(global_keywords + source.get("keywords", [])))

        for item in new_items:
            hits = monitor.keyword_hits(item, keywords)
            queue_rows.append(
                {
                    "discovered_at": checked_at,
                    "source_id": row["id"],
                    "source_name": source["name"],
                    "market": source.get("market", ""),
                    "title": item.title,
                    "url": item.url,
                    "published_at_raw": item.published_at,
                    "fingerprint": item.fingerprint,
                    "trigger_keywords": hits,
                    "status": "needs_metadata_triage" if hits else "low_priority_new_item",
                    "publication_decision": "not_reviewed_not_publishable",
                    "retrieval_method": row.get("retrieval_method", "agent_non_ui_snapshot"),
                }
            )
            if hits:
                summary["review_candidates"] += 1

        prior.update(
            {
                "url": source["url"],
                "parser": source["parser"],
                "transport": "agent_snapshot",
                "last_checked_at": checked_at,
                "last_success_at": checked_at,
                "last_status": "agent_snapshot_bootstrap" if is_bootstrap else "agent_snapshot_ok",
                "last_item_count": len(items),
                "last_content_hash": snapshot_hash(items),
                "seen_fingerprints": list(dict.fromkeys(current_fingerprints + previous_order))[:500],
                "agent_snapshot_complete": complete,
                "agent_snapshot_coverage_gap": str(row.get("coverage_gap", ""))[:500],
            }
        )
        if is_bootstrap:
            prior["agent_snapshot_bootstrapped_at"] = checked_at

        detail = {
            "id": row["id"],
            "status": "bootstrap" if is_bootstrap else "ok",
            "complete": complete,
            "items": len(items),
            "new_items": len(new_items),
            "review_candidates": sum(1 for item in new_items if monitor.keyword_hits(item, keywords)),
            "coverage_gap": row.get("coverage_gap", ""),
        }
        summary["details"].append(detail)
        summary["new_items"] += len(new_items)
        summary["sources_succeeded"] += 1

    summary["duration_ms"] = round((time.monotonic() - started) * 1000)
    state["last_agent_snapshot_run"] = summary
    state["last_agent_snapshot_identity"] = identity
    state.setdefault("agent_snapshot_runs", []).append(summary)
    state["agent_snapshot_runs"] = state["agent_snapshot_runs"][-100:]
    if not no_write:
        monitor.append_queue(queue_path, queue_rows)
        monitor.save_json(state_path, state)
        append_metrics(metrics_path, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="摄入代理获取的官方来源元数据快照")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--metrics", type=Path, default=DEFAULT_METRICS)
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()
    return run(args.config, args.snapshot, args.state, args.queue, args.metrics, args.no_write)


if __name__ == "__main__":
    raise SystemExit(main())
