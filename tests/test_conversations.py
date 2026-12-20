from pathlib import Path
import tempfile
import unittest

from conversations import ConversationStore, HistoryError


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ConversationStore(Path(folder.name) / "test.sqlite3")
        self.store.initialize()
        self.key = "a" * 32
        self.initial = {"revision": 1, "context": {"note": "sample"}, "turns": [
            {"number": 1, "message": "hello", "model_label": "mock", "answer": {"text": "ok"},
             "files": [("attachment-1.txt", b"sample")]}]}
        self.store.write_snapshot(self.key, self.initial)

    def test_storage_roundtrip(self):
        other = ConversationStore(self.store.path)
        self.assertEqual(other.list(), [{"id": self.key, "title": "hello"}])
        snapshot = other.snapshot(self.key)
        self.assertEqual(snapshot["turns"][0]["files"], [("attachment-1.txt", b"sample")])
        self.assertEqual(snapshot["context"]["note"], "sample")
        self.assertEqual(other.attachment(self.key, 1, 1)[2], b"sample")

    def test_stale_write_rejected(self):
        updated = self.store.snapshot(self.key)
        updated["revision"] = 2
        self.store.write_snapshot(self.key, updated, expected_revision=1)
        with self.assertRaises(HistoryError):
            self.store.write_snapshot(self.key, self.initial, expected_revision=1)
        self.assertEqual(self.store.revision(self.key), 2)

    def test_delete_also_removes_attachments_and_rejects_late_write(self):
        self.store.delete(self.key)
        with self.assertRaises(HistoryError):
            self.store.attachment(self.key, 1, 1)
        with self.assertRaises(HistoryError):
            self.store.write_snapshot(self.key, self.initial, expected_revision=1)
        self.assertEqual(self.store.list(), [])
