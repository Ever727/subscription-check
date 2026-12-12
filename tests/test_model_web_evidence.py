"""The model selects public terms; keyword lists are not semantic gates."""

import unittest
from unittest.mock import Mock, patch

from chat_agent import look_up
from materials import Material
from test_agent import finding


class ModelWebEvidenceTest(unittest.TestCase):
    def test_grounded_price_passes_without_chinese_or_english_price_keywords(self):
        quote = "メンバーは毎週1000円です。"
        material = Material("W1", "公開資料", "web", quote, url="https://example.org/terms", turn=1)
        extracted = {"findings": [], "cautions": [], "observations": [finding("pricing_terms", quote, quote, "W1")]}
        with patch("chat_agent.web_materials", return_value=[material]), \
                patch("chat_agent.select_evidence", return_value=([material], {"retrieved_pages": 1})), \
                patch("chat_agent.extract_with_model", return_value=extracted):
            result, _, _, observations, _ = look_up(Mock(), None, [], {"service": "Example", "channel": "", "plan": ""},
                                                "cost", 1, search_tool=Mock(return_value={"status": "complete"}), model_led=True)
        self.assertEqual(result["analysis"]["status"], "complete")
        self.assertEqual(observations[0][1], quote)
        self.assertEqual(observations[0][2]["url"], "https://example.org/terms")

    def test_model_selection_still_cannot_add_a_sentence_absent_from_the_page(self):
        material = Material("W1", "公開資料", "web", "メンバーは毎週1000円です。", url="https://example.org/terms", turn=1)
        fabricated = "メンバーは毎週500円です。"
        extracted = {"findings": [], "cautions": [], "observations": [finding("pricing_terms", fabricated, fabricated, "W1")]}
        with patch("chat_agent.web_materials", return_value=[material]), \
                patch("chat_agent.select_evidence", return_value=([material], {"retrieved_pages": 1})), \
                patch("chat_agent.extract_with_model", return_value=extracted):
            result, _, _, observations, _ = look_up(Mock(), None, [], {"service": "Example", "channel": "", "plan": ""},
                                                "cost", 1, search_tool=Mock(return_value={"status": "complete"}), model_led=True)
        self.assertEqual(observations, [])
        self.assertEqual(result["analysis"]["status"], "no_relevant_terms")


if __name__ == "__main__":
    unittest.main()
