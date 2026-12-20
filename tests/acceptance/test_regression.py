"""Verify archive coverage offline, including paths deliberately left untested."""

import unittest
from unittest.mock import patch

from .regression import run_regression


class ArchiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch("socket.socket.connect", side_effect=AssertionError("禁止外发")), \
                patch("socket.getaddrinfo", side_effect=AssertionError("禁止域名查询")), \
                patch("model_api.ModelClient.request", side_effect=AssertionError("禁止调用模型")):
            cls.report = run_regression()
        cls.rows = cls.report["rows"]

    def test_coverage_and_semantic_status(self):
        self.assertEqual((self.report["legacy_count"], self.report["legacy_turns"],
                          self.report["scenario_count"]), (20, 30, 14))
        self.assertEqual(len(self.rows), 57)
        self.assertEqual(len({(r["case"], r["run"], r["turn"]) for r in self.rows}), 57)
        self.assertFalse([r for r in self.rows if r["status"] != "ok"])
        self.assertTrue(all(r["semantic_accepted"] is None and r["not_executed"] for r in self.rows))

    def test_approved_images_and_raw_pdf_are_distinct(self):
        self.assertEqual(len(self.report["images_checked"]), 7)
        image = next(row for row in self.rows if row["case"] == "08B" and row["turn"] == 2)
        self.assertIn("图片字节对照", image["executed"])
        self.assertIn("图像内容识别", image["not_executed"])
        pdf = next(row for row in self.rows if any(f.endswith(".pdf") for f in row["files"]))
        self.assertEqual(pdf["executed"], ["原始 PDF 直传拦截"])
        self.assertIn("模型往返", pdf["not_executed"])

    def test_public_policies_remain_unverified(self):
        public = [r for r in self.rows if r["case"].startswith("R")]
        self.assertEqual(len(public), 9)
        self.assertTrue(all(r["source_urls_not_fetched"] and
                            "真实网页取证及政策核对" in r["not_executed"] for r in public))
        self.assertEqual(self.report["external_calls"], 0)

    def test_calculation_and_switch_traces(self):
        calculations = [r for r in self.rows if "固定输入金额复算" in r["executed"]]
        self.assertEqual(len(calculations), 8)
        self.assertTrue(any(r["case"] == "06A" and "历史回读" in r["executed"] for r in calculations))
        self.assertEqual({r["case"] for r in self.rows if "新任务隔离" in r["executed"]}, {"07B", "S05"})


if __name__ == "__main__":
    unittest.main()
