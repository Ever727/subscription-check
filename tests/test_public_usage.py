"""Public trial accounting, feedback minimization, and local operator reports."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from conversations import HistoryError
from public_trial.usage import Usage, today


ANSWER = {"id": "fa" * 16, "turn": 1, "solved": True, "source": "friend", "comment": "说明很清楚"}


class PublicUsageTests(unittest.TestCase):
    def usage(self, *args, **kwargs):
        store = Usage(*args, **kwargs)
        self.addCleanup(store.close)
        return store

    def test_distinct_visitor_network_and_site_caps(self):
        u = self.usage(hosted_daily=2, site_daily=3, ip_daily=3, personal_daily=4)
        self.assertEqual(u.quota("me", "a"), {"hosted_left": 2, "personal_left": 3})
        self.assertEqual(u.reserve("me", "a", "hosted"), {"hosted_left": 1, "personal_left": 2})
        self.assertEqual(u.reserve("me", "b", "hosted")["hosted_left"], 0)
        self.assertEqual(u.reserve("me", "a", "personal")["personal_left"], 1)
        u.reserve("other", "a", "hosted")
        for visitor, ip, mode in [("me", "b", "hosted"), ("next", "c", "hosted"), ("next", "a", "personal")]:
            with self.assertRaises(HistoryError) as exc:
                u.reserve(visitor, ip, mode)
            self.assertEqual(exc.exception.status, 429)
        self.assertEqual(u.reserve("next", "c", "personal"), {"hosted_left": 0, "personal_left": 2})
        self.assertEqual(u.report()["visitors"], 3)
        self.assertEqual((u.report()["hosted"], u.report()["personal"]), (3, 2))
        self.assertIsNone(u.report()["solved_rate"])
        self.assertEqual(self.usage(site_daily=0).quota("a", "b"), {"hosted_left": 0, "personal_left": 20})
        with self.assertRaises(HistoryError):
            u.reserve("a", "b", "free")

    def test_concurrent_starts_cannot_exceed_site_or_network_limit(self):
        u = self.usage(site_daily=9, ip_daily=13)

        def attempt(index):
            try:
                u.reserve(str(index), "same", mode)
                return 1
            except HistoryError as failure:
                self.assertEqual(failure.status, 429)
                return 0

        with ThreadPoolExecutor(max_workers=16) as pool:
            for mode, available in (("hosted", 9), ("personal", 4)):
                self.assertEqual(sum(pool.map(attempt, range(40))), available)
        self.assertEqual(u.report()["starts"], 13)

    def test_start_failure_releases_only_the_current_reservation(self):
        u = self.usage(ip_daily=2, site_daily=2)
        args = ("a", "x", "hosted")
        u.reserve(*args)
        u.reserve(*args)
        u.refund("a", "x", "personal")
        self.assertEqual(u.report()["starts"], 2)
        u.refund(*args)
        u.refund(*args)
        self.assertEqual(u.report()["starts"], 1)
        self.assertEqual(u.quota("b", "x")["personal_left"], 1)
        u.reserve("b", "x", "personal")
        u.refund("b", "x", "personal")
        self.assertEqual(u.report()["visitors"], 1)

    def test_retention_and_rollover_with_start_failure_across_midnight(self):
        day = date(2027, 1, 5)
        with patch("public_trial.usage.today", return_value=day) as clock:
            u = self.usage(hosted_daily=2, retention_days=2)
            u.reserve("a", "x", "hosted")
            u.feedback("a", ANSWER)
            u.reserve("a", "x", "hosted")
            clock.return_value = day + timedelta(days=1)
            self.assertEqual(u.quota("a", "x")["hosted_left"], 2)
            u.refund("a", "x", "hosted")
            self.assertEqual(u.report(day.isoformat())["hosted"], 1)
            self.assertEqual(u.report()["visitors"], 0)
            self.assertEqual(u.report(day.isoformat())["feedback"], 1)
            u.feedback("a", dict(ANSWER, turn=2))
            clock.return_value = day + timedelta(days=2)
            u.cleanup()
            self.assertEqual(u.report(day.isoformat())["visitors"], 0)
            self.assertEqual(u.report(day.isoformat())["feedback"], 0)
            self.assertEqual(u.report("2027-01-06")["feedback"], 1)

    def test_feedback_is_editable_per_turn_and_only_counted_once(self):
        u = self.usage()
        self.assertEqual(u.feedback("alice", ANSWER), {"ok": True})
        u.feedback("alice", dict(ANSWER, solved=False, source="invite", comment="未看到微信取消续费路径"))
        u.feedback("alice", dict(ANSWER, turn=2, source="unknown", comment=""))
        u.feedback("bob", ANSWER)
        u.feedback("bob", dict(ANSWER, id="ab" * 16, source="search"))
        report = u.report()
        self.assertNotIn("comments", report)
        self.assertEqual((report["feedback"], report["solved"], report["solved_rate"]), (4, 3, .75))
        self.assertEqual(report["respondents"], 2)
        self.assertEqual(report["sources"], {"unknown": 0, "friend": 0, "invite": 1, "search": 1, "other": 0})
        self.assertEqual(len(u.report(comments=True)["comments"]), 3)

    def test_invalid_feedback_and_obvious_private_data_are_rejected(self):
        u = self.usage()
        invalid = [{"turn": True}, {"turn": 0}, {"solved": 0}, {"source": "ad"}, {"id": "fake"},
                   {"comment": []}, {"extra": "ignored?"}, {"source": []}, {"comment": "字" * 301}]
        invalid.extend({"comment": s} for s in ("alice@example.org", "138 0000 0000", "订单号 1234",
                                                "api_key=abc", "sk-synthetic", "微信号 abc", "密码是123",
                                                "https://example.org", "１２３４５６", "foo\u0000bar"))
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(ValueError):
                u.feedback("visitor", dict(ANSWER, **change))
        self.assertEqual(u.report()["feedback"], 0)

    def test_persistent_counts_read_only_cli_and_no_session_ip_or_key_on_disk(self):
        visitor, ip = "example-visitor", "192.0.2.4"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "usage.sqlite3"
            with closing(Usage(path)) as store:
                store.reserve(visitor, ip, "hosted")
                store.feedback(visitor, ANSWER)
                with self.assertRaises(HistoryError):
                    store.feedback(visitor, dict(ANSWER, comment="sk-synthetic"))
            with closing(Usage(path)) as store:
                self.assertEqual(store.quota(visitor, ip)["hosted_left"], 4)
                before = path.read_bytes()
                for token in (visitor, ip, ANSWER["id"], "sk-synthetic"):
                    self.assertNotIn(token.encode(), before)
                args = [sys.executable, "-B", "-m", "public_trial.usage", "--db", str(path),
                        "--date", today().isoformat()]
                for extra in ([], ["--comments"]):
                    report = json.loads(subprocess.check_output(args + extra, cwd=Path(__file__).resolve().parents[1]))
                    self.assertEqual(report, store.report(comments=bool(extra)))
                    self.assertEqual(ANSWER["comment"] in report.get("comments", []), bool(extra))
                self.assertEqual(path.read_bytes(), before)
