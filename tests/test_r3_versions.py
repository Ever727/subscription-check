"""R3 shares the consent boundary with R2, never its approval or saved context."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.demo import reply
from agent.diagnostics import trace_version
from agent.state import CONTRACT, R2, R3, SNAPSHOTS
from conversations import HistoryError
from storage.service import Service
from tests.acceptance.scenarios import ScriptedTransport
from tests.test_authorization_v25 import question, text_file
from tests.test_repair_authorization_v25 import send
from tests.test_service_v2 import session_data, start_data


class VersionBoundary(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.wire = ScriptedTransport()
        self.enterContext(patch("providers.deepseek.DeepSeek.request", side_effect=AssertionError("real model")))
        self.enterContext(patch("web_tools._request", side_effect=AssertionError("real web")))

    def service(self, version, **options):
        return Service(self.root, v25=version, client_factory=self.wire.client_factory, **options)

    def test_r3_requires_a_controlled_client_and_explicit_transport(self):
        self.assertEqual([trace_version(v) for v in ("v2.4", CONTRACT, R2, R3)], [1, 2, 3, 4])
        self.assertEqual(SNAPSHOTS[R3], "agent-v2.5-r3")
        self.assertNotIn("contract_version", Service(self.root).config())
        with self.assertRaises(ValueError):
            Service(self.root, v25=R3)
        with self.assertRaises(ValueError):
            self.service("v2.5-r4")
        with self.assertRaises(ValueError):
            self.service(True, live_r2=True)
        for live in (False, True):
            service = self.service(R3, live_r2=live)
            session = service.new()
            packet = {**session_data(session), "message": "请解读条款"}
            preview = service.preview(packet)
            for obj in (session, preview, service.config()):
                self.assertEqual(obj["contract_version"], R3)
            self.assertIs(preview["controlled"], not live)
            self.assertEqual(preview["recipient"].startswith("https://"), live)
            with self.assertRaises(ValueError):
                service.preview({**packet, "scope": {"web": True}})
            with self.assertRaises(HistoryError):
                service.set_key("ignored")
        self.assertFalse(self.wire.sent)

    def test_version_and_recipient_mismatches_consume_the_grant_without_sending(self):
        for source, destination in ((R2, R3), (R3, R2), (R3, R3)):
            service = self.service(source)
            other = self.service(destination, live_r2=source == destination)
            grant = service.preview({**session_data(service.new()), "message": "有哪些限制？"})
            with patch.object(service, "config", return_value=other.config()), self.assertRaises(ValueError):
                service.start(start_data(grant))
            with self.assertRaises(HistoryError):
                service.start(start_data(grant))
        self.assertFalse(self.wire.sent)

    def test_r3_review_and_snapshot_round_trip_with_legacy_readers(self):
        service = self.service(R3)
        prompt, rule = "关掉续费还能预约吗？", "关闭续费后，本月仍能预约。"
        preview = service.preview({**session_data(service.new()), "message": prompt,
                                   "attachments": [text_file(rule)]})

        def steps():
            yield reply({"answers": [{"question": question(prompt), "claims": [
                {"text": "本月关闭续费后仍可以预约。", "refs": [{"id": "E2", "quote": rule}]}]}]})
            packet = json.loads(self.wire.sent[-1]["messages"][1]["content"])
            yield reply({"batch": packet["batch"], "review": [{"id": "C1", "status": "supported"}]})

        self.wire.steps = steps()
        session = send(service, preview)
        result = session["turns"][0]["result"]
        self.assertEqual(result["telemetry"]["version"], 4)
        self.assertEqual(result["claims"][0]["evidence"][0]["quote"], rule)
        self.assertEqual(len(self.wire.sent), 2)
        for body in self.wire.sent:
            self.assertEqual(json.loads(body["messages"][1]["content"])["contract_version"], R3)
        self.assertFalse(service.history.path.exists())
        saved = service.save(session_data(session))
        self.assertEqual(service.history.snapshot(saved["id"])["context"]["version"], SNAPSHOTS[R3])
        reopened = self.service(R3)
        self.assertEqual(reopened.read(saved["id"]), saved)
        history = reopened.preview({**session_data(saved), "message": "继续", "history_selection": [1]})
        self.assertEqual(history["questions"][0]["anchors"][0]["quote"], prompt)
        for version in (False, True, R2):
            reader = self.service(version)
            old = reader.read(saved["id"])
            self.assertTrue(old["legacy"])
            self.assertEqual(old["turns"][0]["result"], result)
            with self.assertRaises(HistoryError):
                reader.preview({**session_data(old), "message": "继续"})

    def test_r3_cannot_continue_an_r2_snapshot(self):
        service = self.service(R2)
        prompt = "续费开关在哪？"
        preview = service.preview({**session_data(service.new()), "message": prompt})
        self.wire.steps = iter([reply(tool="ask_user", args={"question": question(prompt), "field": "page"})])
        saved = service.save(session_data(send(service, preview)))
        reader = self.service(R3)
        old = reader.read(saved["id"])
        self.assertTrue(old["legacy"])
        self.assertEqual(old["contract_version"], R2)
        with self.assertRaises(HistoryError):
            reader.preview({**session_data(old), "message": "继续", "history_selection": [1]})
        self.assertEqual(service.history.snapshot(old["id"])["context"]["version"], SNAPSHOTS[R2])
        self.assertEqual(len(self.wire.sent), 1)
