"""Local-only smoke tests. No credentials, public sites or actual news required."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import date
import news_daily
import news_discovery
import news_provider
import run_news


class PipelineTests(unittest.TestCase):
    def test_no_implicit_key(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "example"}, clear=True):
            self.assertIsNone(news_provider._key("deepseek"))

    def test_date_original_and_dedup(self):
        raw = b"""<rss><channel>
        <item><title>Trade notice</title><link>https://example.test/a</link><pubDate>Thu, 01 Jan 2026 16:00:00 GMT</pubDate></item>
        <item><title>Trade notice</title><link>https://example.test/a</link><pubDate>Fri, 02 Jan 2026 00:00:00 GMT</pubDate></item>
        <item><title>Next day</title><link>https://example.test/b</link><pubDate>Fri, 02 Jan 2026 16:00:00 GMT</pubDate></item>
        </channel></rss>"""
        src = news_daily.Source("test", "测试", "全球", "https://example.test/rss", "rss")
        with patch.object(news_daily, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(raw)
            check, notices = news_daily.fetch_source(src, date(2026, 1, 2))
        self.assertEqual(check.state, "checked")
        self.assertEqual(len(notices), 2)
        self.assertEqual([n.url for n in news_daily.deduplicate(notices)], ["https://example.test/a"])

    def test_full_configuration_no_network(self):
        def simulate(source, window):
            return news_daily.Check(source.id, source.label, source.region, "checked"), []
        def local(market, window):
            if market.id != "jp":
                return [], False, 0
            return [dict(market_id=market.id, market=market.name, region=market.region,
                         url="https://example.test/item", title="测试公告",
                         published="2026-01-02T09:00:00+08:00")], True, 0
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            args = ["news_daily.py", "--day", "2026-01-02", "--sources", str(run_news.FEEDS),
                    "--markets", str(run_news.MARKETS), "--brief-dir", folder,
                    "--status-file", str(path / "report.json")]
            with patch("sys.argv", args), patch.dict(os.environ, {"TRADE_NEWS_USE_DEEPSEEK": "0"}), \
                    patch.object(news_daily, "fetch_source", simulate), \
                    patch.object(news_discovery, "local_market_notices", local), \
                    patch("news_local_sources.load_sources", return_value={}), \
                    patch("socket.socket.connect", side_effect=AssertionError("offline")):
                self.assertEqual(news_daily.main(), 0)
                first = path / "外贸新闻日报_2026-01-02.md"
                self.assertIn("https://example.test/item", first.read_text(encoding="utf-8"))
                report = json.loads((path / "market-checks/2026-01-02.json").read_text(encoding="utf-8"))
                self.assertEqual(len(report["markets"]), 56)
                self.assertEqual(sum(m["found"] for m in report["markets"]), 1)
                self.assertEqual(len(json.loads((path / "report.json").read_text(encoding="utf-8"))["checks"]), 15)
                first.write_text("已保留", encoding="utf-8")
                self.assertEqual(news_daily.main(), 0)
                self.assertEqual(first.read_text(encoding="utf-8"), "已保留")


if __name__ == "__main__":
    unittest.main()
