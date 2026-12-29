import unittest

from tests.acceptance import coverage_report as report


class CoverageAudit(unittest.TestCase):
    def setUp(self):
        self.text = report.records("coverage")
        self.flows = report.records("journey")

    def test_frozen_results_are_disjoint_and_complete(self):
        stats = report.audit(self.text, self.flows)
        self.assertEqual([(stats[n, "original"]["passed"], stats[n, "extended"]["passed"])
                          for n in [1, 2, 3]], [(19, 18), (21, 22), (18, 24)])
        self.assertEqual((stats[3, "fresh"]["passed"], stats[3, "fresh"]["total"]), (12, 12))
        self.assertEqual([stats[n, "journey"]["passed"] for n in [2, 3]], [8, 8])
        self.assertEqual((len(self.text), len(self.flows)), (156, 16))
        self.assertEqual(sum(r["calls"] for r in self.text), 370)
        self.assertEqual(sum(r["calls"] for r in self.flows), 45)
        self.assertEqual(sum(r["tokens"] for r in self.text + self.flows), 1903050)

    def test_guard_against_dropping_or_repeating_an_attempt(self):
        with self.assertRaisesRegex(ValueError, "incomplete case"):
            report.audit(self.text[1:], self.flows)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            report.audit(self.text + self.text[:1], self.flows)
        with self.assertRaisesRegex(ValueError, "incomplete journey"):
            report.audit(self.text, self.flows[:-1])

    def test_guard_against_missing_citations_or_selecting_rejected_text(self):
        row = next(r for r in self.text if r["outcome"] == "unavailable")
        row.update(passed=True, reason=None)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            report.audit(self.text, self.flows)
        row = next(r for r in self.text if r["passed"] and r["sources"])
        row["sources"] = []
        with self.assertRaises(ValueError):
            report.audit(self.text, self.flows)

    def test_disallow_changing_version_in_batch(self):
        self.flows[0]["skill_version"] = "changed"
        with self.assertRaisesRegex(ValueError, "skill version"):
            report.audit(self.text, self.flows)

    def test_public_files_are_limited_to_synthetic_answers(self):
        allowed = {"round", "commit", "suite", "case", "passed", "reason", "cases_sha256", "status",
                   "skill_version", "model", "answer", "sources", "outcome", "review", "expressions",
                   "calls", "tokens", "seconds", "web", "question", "check", "files", "fixture_approvals",
                   "fixture_searches", "fixture_pages"}
        for row in self.text + self.flows:
            self.assertLessEqual(row.keys(), allowed)
            for token in ("sk-", "Bearer ", "reasoning_content", "private-data", "/Users/"):
                self.assertNotIn(token, str(row))
