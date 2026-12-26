"""Regression checks for recurring directories, dates and source evidence. No network."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import news_daily as daily
import news_http
import news_diagnostics as audit
import news_discovery as discovery
import news_local_sources as local
import news_sources_additional as kr
import run_news

DAY = date(2026, 12, 26)
RULES = local.load_sources(run_news.HERE)
INDO = next(s for s in RULES["id"] if "Gema" in s.name)
AUS = next(s for s in RULES["au"] if s.index_decode == "bom")
HEADLINE = "New shipment for export trade"
TEXT = "Trade news and additional details about cross-border shipping. " * 4


class Recovery(unittest.TestCase):
    def setUp(self):
        guard = patch("socket.socket.connect", side_effect=AssertionError("unexpected network"))
        guard.start()
        self.addCleanup(guard.stop)

    def article(self, dates):
        metadata = ''.join('<meta property="article:published_time" content="' + d + '">' for d in dates)
        html = (metadata + '<h1>' + HEADLINE + '</h1><p>' + TEXT + '</p>'
                '<aside><time class="entry-date" datetime="2026-12-14"></time></aside>')
        with patch.object(local, "fetch", return_value=html):
            return local.verify(INDO, local.Publication(HEADLINE, "https://gemasumatra.com/ekonomi/news/"))

    def test_prefer_published_over_sidebar_and_convert_to_beijing(self):
        self.assertEqual(self.article(["2026-12-25T16:01:00Z"]).published.date(), DAY)
        self.assertNotEqual(self.article(["2026-12-26T16:01:00Z"]).published.date(), DAY)

    def test_two_primary_timestamps_are_not_a_tie_to_break(self):
        with self.assertRaisesRegex(local.SourceReadError, "冲突"):
            self.article(["2026-12-25T12:00:00Z", "2026-12-26T12:00:00Z"])

    def test_body_cannot_be_headline_repeated_in_navigation(self):
        with self.assertRaisesRegex(local.SourceReadError, "正文"):
            local.check_body("paragraphs", ("<p>" + HEADLINE + "</p>") * 40, HEADLINE)
        with self.assertRaisesRegex(local.SourceReadError, "正文"):
            local.check_body("paragraphs", '<p><script>' + TEXT + '</script></p>', HEADLINE)
        with self.assertRaisesRegex(local.SourceReadError, "正文"):
            local.check_body("transcript", "<p>" + TEXT + "</p>", HEADLINE)
        local.check_body("transcript", '<div id="transcript-control-a">' + TEXT + '</div>', HEADLINE)

    def test_bom_json_limits_host_and_path(self):
        items = [{"url": x, "title": "Tropical cyclone update", "publish_date": "Sat, 26/12/2026 - 10:15"}
                 for x in ["/video/news", "https://example.org/video/news", "/contact"]]
        data = json.dumps({"data": {"search_results": items}})
        result = local.index_items(AUS, AUS.index[0], data)
        self.assertEqual([x.url for x in result], ["https://www.bom.gov.au/video/news"])
        self.assertEqual(result[0].published.isoformat(), "2026-12-26T07:15:00+08:00")

    def test_hong_kong_release_retains_the_displayed_minute(self):
        source = next(r for r in RULES["hk"] if r.article_body == "release")
        text = '2026年12月26日（星期六）<br />\n香港時間12時30分'
        stamp, = local.captures(source.date_regex, text, "date")
        result = local.date_value(source, stamp)
        self.assertEqual(result.isoformat(), '2026-12-26T12:30:00+08:00')

    def test_slow_transfer_with_frequent_chunks_has_a_budget(self):
        from io import BytesIO
        self.assertEqual(news_http.read_bounded(BytesIO(b"abc"), 3, transfer_seconds=1), b"abc")
        with self.assertRaises(ValueError):
            news_http.read_bounded(BytesIO(b"abcd"), 3, transfer_seconds=1)
        with patch.object(news_http, "monotonic", side_effect=[10, 14]), self.assertRaises(TimeoutError):
            news_http.read_bounded(BytesIO(b"abc"), 3, transfer_seconds=3)

    def test_cargo_not_passenger_numbers(self):
        self.assertFalse(local.is_trade(INDO, "Penumpang Angkutan Umum Naik"))
        self.assertTrue(local.is_trade(INDO, "Rute Alternatif Angkutan Barang"))

    def test_korea_requires_document_matching_title(self):
        html = '<a href="/common/download.do?fileId=42&amp;tblKey=GMN">release.pdf</a>'
        with self.assertRaises(local.SourceReadError):
            kr.korea_attachment("<iframe></iframe>", HEADLINE)
        with patch.object(local, "fetch", return_value="unrelated" * 100):
            with self.assertRaises(local.SourceReadError):
                kr.korea_attachment(html, HEADLINE)
        with patch.object(local, "fetch", return_value=HEADLINE + TEXT):
            self.assertTrue(kr.korea_attachment(html, HEADLINE).endswith("fileId=42&tblKey=GMN"))

    def test_source_failure_is_not_an_empty_success(self):
        market = discovery.Market("id", "印尼", "亚洲", "", ())
        with patch.object(local, "fetch", side_effect=TimeoutError):
            result = local.scan_source(INDO, market, DAY)
        self.assertFalse(result.detail["covered"])
        self.assertIn("超时", result.detail["issues"][0])
        with audit.recording() as trail:
            self.assertFalse(audit.archive("https://example.com", [date(2026, 11, 10)], DAY))
        with audit.recording() as second:
            self.assertTrue(audit.archive("https://example.com", [DAY], DAY))
        self.assertIn("未覆盖", trail[0]["issue"])
        self.assertEqual(second[0]["issue"], "")

    def test_fixed_markets_do_not_absorb_supplementary_or_paid_search(self):
        def mock_search(key, market, day, sources):
            if market.id in discovery.SUPPLEMENTS:
                self.assertIsNone(key)
            return [], dict(id=market.id, name=market.name, region=market.region, detail="",
                            state="checked_no_match", pending_candidates=0)
        with patch.object(discovery, "_key", return_value="mock"), \
             patch.object(discovery, "discover_market", side_effect=mock_search):
            _, checks = discovery.discover_markets(DAY, run_news.MARKETS)
        with TemporaryDirectory() as root:
            report = daily.publish_market_checks(Path(root), DAY, [], checks, {})
        self.assertEqual(56, len(report["markets"]))
        self.assertEqual(set(discovery.SUPPLEMENTS), {r["id"] for r in report["supplemental"]})
        self.assertFalse(set(discovery.SUPPLEMENTS).intersection(r["id"] for r in report["markets"]))


if __name__ == "__main__":
    unittest.main()
