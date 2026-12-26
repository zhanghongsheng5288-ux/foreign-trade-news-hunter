import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
MODULE_PATH = SCRIPT_DIR / "agent_snapshot_ingest.py"
SPEC = importlib.util.spec_from_file_location("agent_snapshot_ingest", MODULE_PATH)
ingest = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = ingest
SPEC.loader.exec_module(ingest)


class AgentSnapshotIngestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "config.json"
        self.snapshot = self.root / "snapshot.json"
        self.state = self.root / "state.json"
        self.queue = self.root / "queue.jsonl"
        self.metrics = self.root / "metrics.csv"
        self.config.write_text(
            json.dumps(
                {
                    "high_risk_keywords": ["closed"],
                    "sources": [
                        {
                            "id": "agent_source",
                            "name": "Agent Source",
                            "url": "https://example.test/news",
                            "transport": "agent_web",
                            "parser": "html_links",
                            "market": "测试",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def write_snapshot(self, items, complete=True):
        self.snapshot.write_text(
            json.dumps(
                {
                    "checked_at": "2026-10-15T16:00:00+08:00",
                    "sources": [
                        {
                            "id": "agent_source",
                            "complete": complete,
                            "items": items,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def run_ingest(self):
        return ingest.run(
            self.config,
            self.snapshot,
            self.state,
            self.queue,
            self.metrics,
            False,
        )

    def test_bootstrap_does_not_enqueue_history(self):
        self.write_snapshot([{"title": "Port closed", "url": "https://example.test/news/a"}])
        self.assertEqual(self.run_ingest(), 0)
        self.assertFalse(self.queue.exists())

    def test_second_complete_snapshot_only_enqueues_new_item(self):
        self.write_snapshot([{"title": "Old notice", "url": "https://example.test/news/a"}])
        self.assertEqual(self.run_ingest(), 0)
        self.write_snapshot(
            [
                {"title": "New port closed", "url": "https://example.test/news/b"},
                {"title": "Old notice", "url": "https://example.test/news/a"},
            ]
        )
        self.assertEqual(self.run_ingest(), 0)
        rows = [json.loads(line) for line in self.queue.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "New port closed")
        self.assertEqual(rows[0]["status"], "needs_metadata_triage")

    def test_incomplete_to_complete_snapshot_rebaselines(self):
        self.write_snapshot([], complete=False)
        self.assertEqual(self.run_ingest(), 0)
        self.write_snapshot([{"title": "Existing notice", "url": "https://example.test/news/a"}], complete=True)
        self.assertEqual(self.run_ingest(), 0)
        self.assertFalse(self.queue.exists())

    def test_incomplete_snapshot_can_emit_new_observed_item(self):
        self.write_snapshot([], complete=False)
        self.assertEqual(self.run_ingest(), 0)
        self.write_snapshot(
            [{"title": "Observed port closed", "url": "https://example.test/news/a"}],
            complete=False,
        )
        self.assertEqual(self.run_ingest(), 0)
        rows = [json.loads(line) for line in self.queue.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Observed port closed")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertFalse(state["sources"]["agent_source"]["agent_snapshot_complete"])

    def test_exact_duplicate_snapshot_does_not_append_metrics(self):
        self.write_snapshot([{"title": "Existing notice", "url": "https://example.test/news/a"}])
        self.assertEqual(self.run_ingest(), 0)
        first_metrics = self.metrics.read_text(encoding="utf-8")
        self.assertEqual(self.run_ingest(), 0)
        self.assertEqual(self.metrics.read_text(encoding="utf-8"), first_metrics)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(len(state["agent_snapshot_runs"]), 1)


if __name__ == "__main__":
    unittest.main()
