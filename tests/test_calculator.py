from decimal import Decimal
import unittest

from calculator import calculate


class ArithmeticTest(unittest.TestCase):
    def setUp(self):
        self.inputs = {"p": {"unit": "money", "value": "0.1"},
                       "m": {"unit": "months", "value": "4"}}

    def test_decimal_arithmetic_and_used_inputs(self):
        result, used = calculate("p * max(m - 1, 0)", self.inputs)
        self.assertEqual(result, Decimal("0.3"))
        self.assertEqual(used, {"p", "m"})

    def test_separate_charges_keep_their_multipliers(self):
        inputs = {"price": {"unit": "money", "value": "96"},
                  "fee": {"unit": "money", "value": "18"},
                  "seats": {"unit": "count", "value": "3"}}
        result, _, factors = calculate("price * seats + fee", inputs, with_factors=True)
        self.assertEqual(result, Decimal("306"))
        self.assertEqual(factors, {"price": 3, "fee": 1})

    def test_unsupported_operations_and_mixed_dimensions(self):
        for expression in ("__import__('os')", "p.__class__", "p[0]", "p**2", "sum([p])",
                           "p*99", "[p for x in y]", "p/0", "p+m", "p*p", "p + missing", "ceil(p)"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                calculate(expression, self.inputs)
