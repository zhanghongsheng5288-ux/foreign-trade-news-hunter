import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("incremental_monitor.py")
SPEC = importlib.util.spec_from_file_location("incremental_monitor", MODULE_PATH)
monitor = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)


class IncrementalMonitorTests(unittest.TestCase):
    def test_atom_parser(self):
        body = b'''<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Port closed</title>
        <link href="https://example.test/a"/><updated>2026-10-15T01:00:00Z</updated>
        <summary>Emergency suspension</summary></entry></feed>'''
        items = monitor.parse_atom(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Port closed")
        self.assertIn("closed", monitor.keyword_hits(items[0], ["closed"]))

    def test_rss_parser(self):
        body = b'''<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel><item><title>Port advisory</title>
        <link>https://example.test/notice</link><pubDate>Thu, 22 Oct 2026 01:00:00 GMT</pubDate>
        <description>Temporary navigation restriction</description></item></channel></rss>'''
        items = monitor.parse_rss(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://example.test/notice")
        self.assertEqual(items[0].summary, "Temporary navigation restriction")

    def test_rss_parser_uses_guid_as_link(self):
        body = b'''<rss><channel><item><title>Recall</title>
        <guid>https://example.test/recall</guid></item></channel></rss>'''
        items = monitor.parse_rss(body)
        self.assertEqual(items[0].url, "https://example.test/recall")

    def test_html_filter_and_dedup(self):
        source = {
            "url": "https://example.test/news",
            "include_url_regex": r"example\.test/news/",
            "exclude_title_regex": r"subscribe",
            "max_items": 10,
        }
        body = b'''<a href="/news/a">Port notice</a><a href="/news/a">Port notice</a>
        <a href="/other">Other</a><a href="/news/sub">Subscribe</a>'''
        items = monitor.parse_html_links(body, source)
        self.assertEqual([(item.title, item.url) for item in items], [("Port notice", "https://example.test/news/a")])

    def test_json_api_parser(self):
        source = {"items_path": "results", "fields": {"title": "title", "url": "html_url"}}
        items = monitor.parse_json_api(
            json.dumps({"results": [{"title": "Tariff action", "html_url": "https://example.test/t"}]}).encode(),
            source,
        )
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].fingerprint)

    def test_atomic_json_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            monitor.save_json(path, {"ok": True})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"ok": True})


if __name__ == "__main__":
    unittest.main()
