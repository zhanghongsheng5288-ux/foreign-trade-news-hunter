"""Portable runner for the Foreign Trade News Hunter skill."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta

HERE = Path(__file__).resolve().parent
MARKETS = HERE / "deploy" / "news-markets.json"
FEEDS = HERE / "deploy" / "news-sources.json"


def check():
    import news_daily, news_discovery, news_local_sources, incremental_monitor
    import news_sources_additional, news_sources_asia, news_sources_americas, news_sources_malaysia
    import agent_snapshot_ingest, global_discovery_queries
    markets = news_discovery.load_markets(MARKETS)
    feeds = news_daily.load_sources(FEEDS)
    local = news_local_sources.load_sources(HERE)
    ids = {m.id for m in markets}
    if set(local) - ids - news_discovery.SUPPLEMENTS.keys() or {f.market_id for f in feeds if f.market_id} - ids:
        raise ValueError("部分来源指向未知市场")
    if news_discovery.SUPPLEMENTS.keys() - local.keys():
        raise ValueError("缺少名单外的补充来源")
    cfg = json.loads(incremental_monitor.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    errs = incremental_monitor.validate_config(cfg)
    if errs:
        raise ValueError(" / ".join(errs))
    plan = global_discovery_queries.build(date(2026, 1, 1))
    counts = (len(ids), sum(map(len, local.values())), len(feeds), len(cfg["sources"]), len(plan))
    if any(a < b for a, b in zip(counts, (56, 170, 15, 6, 16))):
        raise ValueError(f"与分享版清单不符，请检查解压是否完整或是否修改过来源配置。实际数量 {counts}")
    for path in ("SKILL.md", "references/markets.md", "references/quality-gates.md",
                 "references/runtime-operations.md", "references/retrieval-budget.md",
                 "references/global-discovery.md", "references/user-contract.md",
                 "references/source-directory.csv", "references/africa-latin-america.csv"):
        if not (HERE.parent / path).is_file():
            raise ValueError("缺少文件 " + path)
    print("配置检查通过。%d 个市场，%d 条当地采集规则，%d 个机构订阅，%d 个增量来源，%d 组检索词。" % counts)
    from importlib.util import find_spec
    print("PDF 文字备用读取：" + ("可用 pypdf" if find_spec("pypdf") else "未安装可选的 pypdf"))
    missing = [exe for exe in ("pdftotext", "pdftoppm", "tesseract") if not shutil.which(exe)]
    if missing:
        print("可选工具未找到，部分 PDF 或扫描件需另行核对。缺少 " + ", ".join(missing))
    else:
        print("已找到 PDF 和 OCR 命令。扫描识别另需 Tesseract 英文语言包。")
    print("自检仅检查本地文件和配置，未联网，未调用付费服务。")


def main():
    parser = argparse.ArgumentParser(description="外贸新闻猎手 · 本地自检与候选采集")
    parser.add_argument("--check", action="store_true", help="离线检查，不发请求")
    parser.add_argument("--day", type=date.fromisoformat, help="统计日 YYYY-MM-DD，默认北京时间昨天")
    parser.add_argument("--output", type=Path, default=Path.home() / "外贸新闻猎手", help="可写的工作目录")
    parser.add_argument("--market-scan-only", action="store_true", help="只生成市场核查记录")
    parser.add_argument("--deepseek", action="store_true", help="使用自己的 DeepSeek API 补查并翻译，可能产生费用")
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        parser.error("请使用 Python 3.9 或更新版本，推荐 3.11 以上")
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        if args.check:
            check()
            return 0
    except ZoneInfoNotFoundError:
        parser.error("缺少时区数据，请在当前 Python 环境安装 tzdata 后重试")
    except (ImportError, OSError, ValueError, KeyError) as exc:
        parser.error("请核对解压目录和配置文件。" + str(exc))
    day = args.day or today - timedelta(days=1)
    if day >= today:
        parser.error("请选择已结束的北京时间自然日。")
    home = args.output.expanduser().resolve()
    if home == HERE.parent or HERE.parent in home.parents:
        parser.error("请把输出目录放在 Skill 安装目录以外。")
    env = os.environ.copy()
    env.pop("TRADE_NEWS_USE_DEEPSEEK", None)
    if args.deepseek:
        if not env.get("DEEPSEEK_API_KEY", "").strip():
            parser.error("未配置自己的 DEEPSEEK_API_KEY。可去掉 --deepseek 使用公开来源。")
        env["TRADE_NEWS_USE_DEEPSEEK"] = "1"
    else:
        env.pop("DEEPSEEK_API_KEY", None)
    drafts = home / "06_运行状态" / "采集初稿"
    status = home / "06_运行状态" / f"机构核查_{day}.json"
    command = [sys.executable, "-B", str(HERE / "news_daily.py"), "--day", str(day),
               "--brief-dir", str(drafts), "--status-file", str(status),
               "--sources", str(FEEDS), "--markets", str(MARKETS)]
    if args.market_scan_only:
        command.append("--market-scan-only")
    print(f"正在采集 {day} 的公开资料，工作目录为 {home}", flush=True)
    result = subprocess.run(command, env=env)
    report = drafts / "market-checks" / f"{day}.json"
    if report.exists():
        print("市场记录", report)
    else:
        print("缺少该日市场记录，市场覆盖未验证。")
    if not args.market_scan_only:
        draft = drafts / f"外贸新闻日报_{day}.md"
        if draft.exists():
            print("待复核初稿", draft)
        print("请继续按 SKILL.md 完成区域检索、原文核实和中文终审。")
    return result.returncode or (0 if report.is_file() else 1)


if __name__ == "__main__":
    raise SystemExit(main())
