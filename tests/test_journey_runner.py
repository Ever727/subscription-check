from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from tests.acceptance import journeys
from tests.acceptance.v3 import REPLAY
from tests.test_v3_runtime import Wire, YES, packet, tool


class JourneyTests(TestCase):
    def setUp(self):
        for name in ["socket.getaddrinfo", "socket.socket"]:
            self.enterContext(patch(name, side_effect=AssertionError))

    def run_case(self, name, *steps):
        wire = Wire(steps)
        rows = []
        with patch("model_api.ModelClient.request", side_effect=wire):
            journeys.exercise(name, "offline-fixture-key", journeys.base.skill_version(),
                              rows.append, 10000)
        for text in journeys.EXPECTED.values():
            self.assertNotIn(text, str(wire.calls))
        return rows, wire.calls

    def test_opt_in_required(self):
        with patch.object(journeys, "exercise", side_effect=AssertionError), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(journeys.main([]), 0)
            for args in [["--live"], ["--live", "doc", "doc"], ["--live", "hidden"], ["--li", "cost"]]:
                with self.assertRaises(SystemExit):
                    journeys.main(args)

    def test_followups_use_previous_authorized_material(self):
        for name in ("cost", "pages"):
            rows, calls = self.run_case(name, REPLAY[name + "-1"], YES, REPLAY[name + "-2"], YES)
            self.assertEqual(len(rows), 2)
            data = packet(calls[2])
            self.assertEqual(data["turn"], 2)
            self.assertIn("E1", {d["id"] for d in data["documents"]})
            self.assertIn("E2", {d["id"] for d in data["documents"]})
            self.assertFalse(rows[1]["fixture_pages"])
        self.assertTrue(data["later_observation"])
        self.assertTrue(data["same_subscription"])

    def test_fixed_word_attachment_is_parsed(self):
        _, calls = self.run_case("doc", "首月1元。〔E1〕", YES)
        self.assertIn("示例视频", str(packet(calls[0])["documents"]))

    def test_web_pages_are_local_and_approval_bound(self):
        rows, _ = self.run_case("linked", tool("read_webpage", link="L1"),
                                tool("read_webpage", link="L2"), "按年卡说明办理。〔W1_2〕", YES)
        self.assertEqual(rows[0]["fixture_pages"], [journeys.PAGE, journeys.TERMS])
        self.assertEqual(rows[0]["fixture_approvals"], ["domain"])
        rows, _ = self.run_case("search", tool("propose_search", service="夏湾播放器", keywords="订阅价"),
                                tool("read_webpage", link="L1"), "年付168元。〔W1_1〕", YES)
        self.assertEqual(rows[0]["fixture_pages"], [journeys.PAGE])
        self.assertEqual(rows[0]["fixture_approvals"], ["research"])
        self.assertTrue(rows[0]["fixture_searches"])
        self.assertGreater(journeys.long_text().index("最低付费期"), 12000)
