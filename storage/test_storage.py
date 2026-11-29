import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from storage.events import EventConflict
from storage.journal import Journal
from storage.sync import sync


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "events.db"
        self.journal = Journal(self.path)
        self.args = ("test-session", 1, 1, "decision", {"occupancy": 2, "chosen": "<fold>"})

    def test_retry_is_persistent_and_conflicting_rewrite_fails(self):
        self.journal.append(*self.args)
        reopened = Journal(self.path)
        reopened.append(*self.args)
        with self.assertRaises(EventConflict):
            reopened.append(*self.args[:4], {"chosen": "call"})
        self.assertEqual(len(reopened.pending()), 1)
        self.assertEqual(reopened.events("test-session")[0]["payload"], self.args[-1])

    def test_invalid_event_is_never_queued(self):
        with self.assertRaises(ValueError):
            self.journal.append("test-session", True, 0, "decision", {})
        self.assertEqual(self.journal.pending(), [])

    @patch("storage.sync.build_opener")
    def test_partial_response_allows_replay(self, factory):
        self.journal.append(*self.args)
        response = factory.return_value.open.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{"accepted":0}'
        with self.assertRaises(ValueError):
            sync(self.journal, "https://example.test", "test")
        self.assertEqual(len(self.journal.pending()), 1)
        response.read.return_value = b'{"accepted":1}'
        self.assertEqual(sync(Journal(self.path), "https://example.test", "test"), 1)
        self.assertEqual(self.journal.pending(), [])
        request = factory.return_value.open.call_args[0][0]
        self.assertEqual(json.loads(request.data)["events"], self.journal.events("test-session"))

    def test_unencrypted_remote_target_is_rejected(self):
        with self.assertRaises(ValueError):
            sync(self.journal, "http://example.test", "test")

    def test_report_preserves_observations_as_text(self):
        self.journal.append(*self.args)
        path = self.journal.report("test-session", Path(self.tmp.name) / "session.html")
        self.assertIn("&lt;fold&gt;", path.read_text())
        self.assertNotIn("<fold>", path.read_text())


if __name__ == "__main__":
    unittest.main()
