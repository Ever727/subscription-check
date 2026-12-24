"""Exact model-requested arithmetic, including the two observed total errors."""
import unittest

from agent.v3.arithmetic import MAX_LENGTH, calculate, normalize


class ArithmeticTests(unittest.TestCase):
    def test_fees(self):
        cases = {
            "2*11+4*26": "126.00",
            "22＋104": "126.00",
            "17.60*3*5 + 23.40*3*7 + 32.50 - 68.90": "719.00",
            "264＋491.40＋32.50−68.90": "719.00",
            "12.80 × 3 + 19.90 × 5": "137.90",
            "46.80×7×4": "1310.40",
            "3*2*15+20": "110.00",
            "3*38+4*59+12-45": "317.00",
        }
        for expression, expected in cases.items():
            with self.subTest(expression=expression):
                self.assertEqual(calculate(expression), expected)

    def test_priority_and_full_width_input(self):
        self.assertEqual(normalize("（１２．６　＋ ３）＊２／４－１×２÷２−５"), "(12.6 + 3)*2/4-1*2/2-5")
        self.assertEqual(calculate("（１２．６　＋ ３）＊２／４－１×２÷２−５"), "1.80")
        self.assertEqual(calculate(" 10 - 1 - 2 * 12 / 6 / 2 "), "7.00")
        self.assertEqual(calculate("-(+3 + 4) * -2"), "14.00")
        self.assertEqual(calculate("1 - (-2) + 3 / -2"), "1.50")
        self.assertEqual(calculate("-1/8"), "-0.125")
        self.assertEqual(calculate("-0.00"), "0.00")

    def test_precision_without_intermediate_rounding(self):
        self.assertEqual(calculate("0.10+0.20"), "0.30")
        self.assertEqual(calculate("9007199254740993.01-9007199254740993"), "0.01")
        self.assertEqual(calculate("1 / 3 * 3"), "1.00")
        self.assertEqual(calculate("0.000000000001"), "0.000000000001")
        self.assertEqual(calculate("1/4096"), "0.000244140625")
        self.assertEqual(calculate("003.50000"), "3.50")
        for expression in ("1/3", "1/8192", "0.0000000000001"):
            with self.subTest(expression=expression), self.assertRaisesRegex(ValueError, "舍入"):
                calculate(expression)
        for expression in ("10/0", "10 ÷ (-0.000)", "7/(5-5)"):
            with self.subTest(expression=expression), self.assertRaisesRegex(ValueError, "零|0"):
                calculate(expression)

    def test_invalid_tokens_are_never_stripped_or_executed(self):
        for expression in (
            None, True, 1, [], "", "  ", "1\n", "\t3", "5\x00", "1 2", "1　2",
            "3. 4", ".2", "2.", "2..3", "()","(3", "5)", "2(4)", "(2)4", "(2)(4)",
            "1,200", "1，200", "2元", "５０％", "1e3", "2_000", "²", "①", "٣",
            "1+2=3", "1＋2＝4", "1 +", "2 ** 3", "1//2", "3^4", "1%2", "1:2",
            "2 ×× 3", "--1", "4 + * 5", "3+1# comment", "abs(-1)", "__import__('x')",
            "0 or 2", "[]", "1.2.real", "1\u200b2", "\ud800", "4x3", "1/2;0",
        ):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                calculate(expression)
        with self.assertRaises(ValueError) as caught:
            calculate("1 + PRIVATE_IDENTIFIER")
        self.assertNotIn("PRIVATE_IDENTIFIER", str(caught.exception))

    def test_work_and_magnitude_bounds(self):
        self.assertEqual(calculate("1".ljust(MAX_LENGTH)), "1.00")
        self.assertEqual(calculate("(" * 16 + "1" + ")" * 16), "1.00")
        self.assertEqual(calculate("+".join(["1"] * 65)), "65.00")
        self.assertEqual(calculate("9" * 18), "9" * 18 + ".00")
        for expression in (
            "1".ljust(MAX_LENGTH + 1), "(" * 17 + "1" + ")" * 17,
            "+".join(["1"] * 66), "9" * 19, "9" * 18 + "+1",
            "*".join(["9" * 18] * 8 + ["0"]), "/".join(["1"] + ["9" * 18] * 8),
        ):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                calculate(expression)
