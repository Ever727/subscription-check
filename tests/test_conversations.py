import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import chat_request, confirm_request
from chat_agent import analyze_chat
from conversations import ConversationStore, HistoryError
from model_api import ModelError
from test_agent import COMPLETE_TERMS, OFFER, PNG, TERMS, client_with, turn, upload


FIRST_CHAT = "a" * 32
SECOND_CHAT = "b" * 32


class ConversationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "private-data" / "conversations.sqlite3"
        self.store = ConversationStore(self.database)
        self.store.initialize()
        patcher = patch("app.PROFILES.resolve", return_value=SimpleNamespace(profile=SimpleNamespace(label="模拟模型")))
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, store, client, identifier, *, after=0, **data):
        with patch("app.HISTORY", store), patch("app.connect", return_value=client):
            return chat_request({"conversation_id": identifier, "after_turn": after, "consent": True, **data})

    def test_reopen_history_and_resume_from_saved_attachment(self):
        entries = [{**entry, "source_id": "F1"} for entry in COMPLETE_TERMS]
        client = client_with(
            turn(*entries), turn(same_subscription=True, months=3, duration_quote="按三个月算", focus="cost"),
        )
        sent = self.send(self.store, client, FIRST_CHAT, attachments=[upload("截图.png", PNG)])
        self.assertTrue(sent["answer"]["needs_review"])
        self.assertIsNone(sent["answer"]["estimate"])
        self.assertNotIn("pending_estimate", sent)
        self.assertNotIn("context", sent)

        # Read the same conversation from a new store instance after the old expiry interval.
        with self.store.connection() as db:
            db.execute("UPDATE conversations SET updated_at = updated_at - ?", (3 * 60 * 60 * 10**9,))
        reopened = ConversationStore(self.database)
        reopened.initialize()
        self.assertEqual(reopened.list(), [{"id": FIRST_CHAT, "title": "截图.png"}])
        self.assertEqual(reopened.read(FIRST_CHAT), {"turns": [sent]})
        self.assertEqual(reopened.attachment(FIRST_CHAT, 1, 1), ("截图.png", "image/png", PNG))

        result = self.send(reopened, client, FIRST_CHAT, after=1, message="按三个月算")
        self.assertEqual(result["number"], 2)
        self.assertEqual(result["answer"]["facts"][0]["values"][0]["sources"][0]["turn"], 1)
        content = client.create.call_args.kwargs["input"][0]["content"]
        self.assertTrue(all(part["type"] == "input_text" for part in content))
        confirmation = {"conversation_id": FIRST_CHAT, "turn": 2, "confirmed": True}
        with patch("app.HISTORY", reopened):
            with self.assertRaises(ValueError):
                confirm_request({**confirmation, "confirmed": False})
            answer = confirm_request(confirmation)
            self.assertEqual(confirm_request(confirmation), answer)
        self.assertEqual(answer["estimate"]["amount"], "51.00 元")
        self.assertNotIn("needs_review", answer)
        self.assertEqual(self.store.read(FIRST_CHAT)["turns"][1]["answer"], answer)

    def test_conversations_keep_separate_context_and_failed_turns_are_not_saved(self):
        self.send(self.store, client_with(turn(*COMPLETE_TERMS)), FIRST_CHAT, message=OFFER + TERMS)
        other = client_with(turn(same_subscription=True, months=3, duration_quote="按三个月算"))
        result = self.send(self.store, other, SECOND_CHAT, message="按三个月算")
        self.assertEqual(result["number"], 1)
        self.assertIsNone(result["answer"]["estimate"])
        for part in other.create.call_args.kwargs["input"][0]["content"]:
            self.assertNotIn("已识别的上下文", part["text"])
        with self.assertRaises(ModelError):
            self.send(self.store, client_with(ModelError("模拟连接失败")), FIRST_CHAT, after=1, message="再算一下")
        self.assertEqual(len(self.store.read(FIRST_CHAT)["turns"]), 1)
        self.assertEqual([row["id"] for row in self.store.list()], [SECOND_CHAT, FIRST_CHAT])

    def test_competing_writes_cannot_overwrite_context_or_duplicate_a_turn(self):
        self.send(self.store, client_with(turn(*COMPLETE_TERMS)), FIRST_CHAT, message=OFFER + TERMS)
        previous = self.store.context(FIRST_CHAT, 1)
        first = analyze_chat(
            {"message": "按三个月算", "consent": True},
            lambda: client_with(turn(same_subscription=True, months=3, duration_quote="按三个月算")),
            previous=previous,
        )
        second = analyze_chat(
            {"message": "再看看续费", "consent": True},
            lambda: client_with(turn(same_subscription=True, focus="renewal")),
            previous=previous,
        )
        self.store.append(FIRST_CHAT, first, "模拟模型")
        with self.assertRaises(HistoryError) as stale:
            self.store.append(FIRST_CHAT, second, "模拟模型")
        self.assertEqual(stale.exception.status, 409)
        with self.assertRaises(HistoryError):
            self.store.context(FIRST_CHAT, 1)
        self.assertEqual(self.store.context(FIRST_CHAT, 2)["months"], 3)
        self.assertEqual(self.store.read(FIRST_CHAT)["turns"][1]["message"], "按三个月算")
