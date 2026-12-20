import base64
from dataclasses import replace
from pathlib import Path
import unittest

from conversations import HistoryError
from model_profiles import Profile
from previews import PREVIEW_TTL, PreviewStore


MATERIALS = Path(__file__).resolve().parents[1] / "docs" / "acceptance"
PROFILE = Profile("test", "mock", "https://example.com", "fixture", protocol="chat")
KEY = "a" * 32


def upload(path):
    data = base64.b64encode((MATERIALS / path).read_bytes()).decode("ascii")
    return {"attachments": [{"name": "original-name" + Path(path).suffix, "data": data}]}


class PreviewTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.store = PreviewStore(clock=lambda: self.now)

    def prepare(self, data=None):
        return self.store.prepare(KEY, 1, PROFILE, data or {"message": "sample"})

    def consume(self, preview, revision=1, profile=PROFILE, consent=True):
        return self.store.consume(KEY, revision, profile, preview["preview_id"], consent=consent)

    def test_cannot_edit_or_reuse_preview(self):
        preview = self.prepare()
        preview["content"][0]["text"] = "changed"
        self.assertEqual(self.consume(preview), [{"type": "input_text", "text": "sample"}])
        with self.assertRaises(HistoryError):
            self.consume(preview)

    def test_consent_version_and_recipient(self):
        with self.assertRaises(ValueError):
            self.consume(self.prepare(), consent=False)
        with self.assertRaises(HistoryError):
            self.consume(self.prepare(), revision=2)
        with self.assertRaises(HistoryError):
            self.consume(self.prepare(), profile=replace(PROFILE, base_url="https://other.example"))

    def test_replaced_cancelled_and_expired_previews(self):
        original = self.prepare()
        replacement = self.prepare({"message": "changed"})
        with self.assertRaises(HistoryError):
            self.consume(original)
        self.store.invalidate(KEY)
        with self.assertRaises(HistoryError):
            self.consume(replacement)
        current = self.prepare()
        self.now += PREVIEW_TTL
        with self.assertRaises(HistoryError):
            self.consume(current)

    def test_image_matches_the_reviewed_bytes_and_whole_pdf_is_rejected(self):
        path = "images/01-active.png"
        preview = self.prepare(upload(path))
        self.assertNotIn("original-name", str(preview))
        content = self.consume(preview)
        self.assertEqual(preview["content"], content)
        self.assertEqual(base64.b64decode(content[0]["image_url"].split(",")[1]), (MATERIALS / path).read_bytes())
        with self.assertRaisesRegex(ValueError, "PDF"):
            self.prepare(upload("scenarios/fixtures/subscription-plan.pdf"))

    def test_docx_only_exposes_extracted_text(self):
        preview = self.prepare(upload("scenarios/fixtures/subscription-plan.docx"))
        part, = self.consume(preview)
        self.assertEqual(set(part), {"type", "text"})
        self.assertIn("示例视频", part["text"])

    def test_mismatched_extension_is_rejected(self):
        data = upload("images/01-active.png")
        data["attachments"][0]["name"] = "wrong.pdf"
        with self.assertRaises(ValueError):
            self.prepare(data)
