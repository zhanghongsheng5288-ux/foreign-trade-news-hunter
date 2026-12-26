"""Offline checks for recovery, provenance and archive parsing."""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import date, datetime
from gzip import compress
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import incremental_monitor as monitor
import news_daily as daily
import news_http
import news_local_sources as local
import news_sources_malaysia as my
import run_news

DAY = date(2026, 12, 23)
STAMP = datetime(2026, 12, 23, 10, tzinfo=daily.BEIJING)
SOURCES = local.load_sources(run_news.HERE)


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        no_net = patch("socket.socket.connect", side_effect=AssertionError("unmocked network"))
        no_net.start()
        self.addCleanup(no_net.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_direct_batch_checkpoint_retry(self):
        config = self.root / "config.json"
        config.write_text(json.dumps({"sources": [
            {"name": "Example", "id": "test", "url": "https://example.test/rss", "parser": "rss"}
        ]}), encoding="utf-8")
        state, queue, metrics = [self.root / name for name in ("state", "queue", "metrics")]
        def batch(count):
            return ("<rss><channel>" + "".join(
                f"<item><title>Trade {i}</title><link>https://example.test/{i}</link></item>"
                for i in range(count)) + "</channel></rss>").encode()

        def run(n):
            with patch.object(monitor, "fetch", return_value=(batch(n), {}, 0)), redirect_stdout(StringIO()):
                return monitor.run(config, state, queue, metrics, set(), False)

        self.assertEqual(run(1), 0)
        with patch.object(monitor, "save_json", side_effect=OSError("checkpoint failed")):
            with self.assertRaises(OSError):
                run(36)
        first = queue.read_bytes()
        self.assertEqual(len(first.splitlines()), 35)
        self.assertEqual(run(36), 0)
        self.assertEqual(queue.read_bytes(), first)
        self.assertEqual(len({json.loads(line)["fingerprint"] for line in first.splitlines()}), 35)

    def test_summary_change_without_title_change(self):
        make = lambda text: monitor.Item("Port notice", "https://example.test", "", text).fingerprint
        self.assertNotEqual(make("open"), make("closed"))
        self.assertEqual(make("fully  open"), make("fully open"))

    def test_gzip_and_size_limits(self):
        raw = b"RSS" * 50
        self.assertEqual(news_http.read_bounded(BytesIO(compress(raw)), 200), raw)
        with self.assertRaises(ValueError):
            news_http.read_bounded(BytesIO(compress(raw)), 50)
        with self.assertRaises(OSError):
            news_http.read_bounded(BytesIO(compress(raw)[:-3]), 200)
        short = BytesIO(b"partial")
        short.headers = {"Content-Length": "24"}
        with self.assertRaises(OSError):
            news_http.read_bounded(short, 30)

    def test_local_calendar_and_non_article_dates(self):
        self.assertEqual(daily.feed_local_day("December 23, 2026"), DAY)
        self.assertIsNone(daily.feed_local_day("December 99, 2026"))
        self.assertEqual(local.date_value(SOURCES["tw"][0], "115-12-23"), DAY)
        self.assertIsNone(local.date_value(SOURCES["sg"][0], "115-12-23"))
        src = next(r for r in SOURCES["la"] if "Laotian Times" in r.name)
        page = ('<meta property="article:published_time" content="2026-12-23T05:00:00Z">'
                '<h1>Laos exports report</h1><p>' + "Export goods " * 30 + '</p>'
                '<time datetime="2026-12-24T10:00:00Z">Related articles</time>')
        item = local.Publication("Laos exports report", "https://laotiantimes.com/2026/12/23/test")
        with patch.object(local, "fetch", return_value=page):
            self.assertEqual(local.effective_day(local.verify(src, item).published), DAY)

    def test_unverified_local_day_not_timestamp(self):
        src = daily.Source("sg", "Example", "全球", "https://example.test", "feed_candidate")
        note = daily.Notice(src, "Port notice", "", src.url, STAMP, "local_day", str(DAY))
        market = dict(id="sg", name="Example", region="全球", state="failed", detail="")
        row = daily.publish_market_checks(self.root, DAY, [note], [market], {})["markets"][0]
        self.assertEqual(row["state"], "candidate")
        self.assertEqual(row["items"][0]["local_date"], str(DAY))
        self.assertNotIn("published_at", row["items"][0])
        self.assertEqual((row["originals"], row["feed_candidates"]), (0, 1))

    def test_original_wins_over_feed_regardless_of_order(self):
        market = dict(id="sg", name="Example", region="全球", state="verified", detail="")
        def note(kind):
            src = daily.Source("sg", "Example", "全球", "https://example.test", kind)
            return daily.Notice(src, kind, "", src.url, STAMP)
        for items in ([note("market"), note("feed_candidate")], [note("feed_candidate"), note("market")]):
            row = daily.publish_market_checks(self.root, DAY, items, [market], {})["markets"][0]
            self.assertEqual((row["found"], row["originals"], row["feed_candidates"]), (1, 1, 0))
            self.assertEqual(daily.deduplicate(items)[0].title, "market")

    def test_malformed_future_year_cannot_extend_archive_coverage(self):
        src = SOURCES["bn"][0]
        rows = [
            local.Publication("Archive", "https://example.test/a", date(2026, 1, 23)),
            local.Publication("Archive", "https://example.test/b", date(2926, 12, 4)),
            local.Publication("Undated", "https://example.test/c", None),
        ]
        with patch.object(local, "fetch", return_value=""), patch.object(local, "index_items", return_value=rows), \
             patch.object(local, "verify", return_value=rows[1]):
            detail = local.scan_source(src, None, DAY).detail
        self.assertEqual(detail["date_to"], "2026-01-23")
        self.assertFalse(detail["covered"])
        self.assertEqual(detail["verified_originals"], 0)
        self.assertTrue(any("异常" in issue for issue in detail["issues"]))

    def test_future_year_does_not_cover_a_gap_in_feed(self):
        feed = daily.Source("test", "Port", "Asia", "https://example.test/rss", "rss")
        entries = [("Trade", "", "https://example.test/" + d, d + "T12:00:00+08:00")
                   for d in ("2026-01-23", "2926-12-04")]
        with patch.object(daily, "build_opener") as op, patch.object(daily, "feed_entries", return_value=entries):
            op.return_value.open.return_value = BytesIO(b"test")
            check, items = daily.fetch_source(feed, DAY)
        self.assertEqual(check.state, "incomplete")
        self.assertEqual(check.newest, "2026-01-23")
        self.assertEqual(check.uncertain_dates, 1)
        self.assertEqual(items, [])

    def test_pdf_attachment_must_match_notice(self):
        src = SOURCES["sg"][0]
        url = "https://www.mpa.gov.sg/media-centre/details/test"
        title = "PORT MARINE NOTICE NO. 11 OF 2026 - PORT CLEARANCE"
        page = f'<h1>{title}</h1><p>' + 'Navigation ' * 24 + '</p><a href="/api/media/example.pdf">PDF</a>'
        item = local.Publication(title, url, STAMP)
        for number, day in [(12, 23), (11, 22)]:
            text = f"Port Marine Notice No. {number} of 2026\n{day} Dec 2026\n" + "Cargo " * 50
            with patch.object(local, "fetch", side_effect=[page, text]), self.assertRaises(local.SourceReadError):
                local.verify(src, item)
        with patch.object(local, "fetch", side_effect=[page, title + "\n23 Dec 2026\n" + "Cargo " * 50]):
            self.assertTrue(local.verify(src, item).attachment_url.endswith(".pdf"))

    def test_malaysia_requires_reading_original(self):
        market = type("Market", (), {"id":"my", "name":"MY", "region":"东亚及东南亚"})()
        rss = ('<rss><channel><item><title>Trade news</title><pubDate>Wed, 23 Dec 2026 01:00:00 GMT</pubDate>'
               '<link>https://www.matrade.gov.my/en/about-matrade/press-release/item</link>'
               '<description>' + 'Exports ' * 24 + '</description></item></channel></rss>')
        with patch.object(my, "fetch_html", side_effect=[rss, OSError("offline")]) as fetch:
            items, _, gaps = my.discover_local_notices(market, DAY)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(items, [])
        self.assertEqual(gaps, 1)


if __name__ == "__main__":
    unittest.main()
