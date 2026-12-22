"""Bounded Decimal arithmetic for named amounts and quantities."""

import ast
import re
from decimal import Decimal, ROUND_CEILING, localcontext


def decimal_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.\d{1,6})?", value):
        raise ValueError("计算输入必须是有界、非负的十进制数。")
    return Decimal(value)


def calculate(expression, inputs, *, with_factors=False):
    """Whitelist AST interpreter. Return exact value and referenced input ids."""
    if not isinstance(expression, str) or not 0 < len(expression) <= 240:
        raise ValueError("费用表达式过长或为空。")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, RecursionError) as error:
        raise ValueError("费用表达式格式无效。") from error
    if sum(1 for _ in ast.walk(tree)) > 80:
        raise ValueError("费用表达式过于复杂。")
    used = set()

    def additive_units(left, right):
        # Bare 0/1 retain their role as bounds or offsets. Ignore counts
        # once priced (a seat charge and an activation fee are both money).
        if left and right and left != right:
            raise ValueError("不能将月份与购买数量直接相加减或比较。")
        return left or right

    def visit(node):
        if isinstance(node, ast.Name) and node.id in inputs:
            used.add(node.id)
            item = inputs[node.id]
            money = item["unit"] == "money"
            return (decimal_value(item["value"]), int(money), {node.id: Decimal(1)} if money else {},
                    frozenset() if money else frozenset((item["unit"],)))
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value in (0, 1):
            return Decimal(node.value), 0, {}, frozenset()
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, ld, lf, lu = visit(node.left)
            right, rd, rf, ru = visit(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                if ld != rd:
                    raise ValueError("不能将金额与月份或数量直接相加减。")
                units = additive_units(lu, ru)
                value, dimension = (left + right if isinstance(node.op, ast.Add) else left - right), ld
                sign = 1 if isinstance(node.op, ast.Add) else -1
                factors = {key: lf.get(key, 0) + sign * rf.get(key, 0) for key in lf.keys() | rf.keys()}
            elif isinstance(node.op, ast.Mult):
                value, dimension = left * right, ld + rd
                units = lu | ru
                factors = {key: factor * (right if ld else left) for key, factor in (lf if ld else rf).items()}
            else:
                if not right:
                    raise ValueError("费用表达式不能除以零。")
                if rd:
                    raise ValueError("费用表达式不能以金额作除数。")
                value, dimension = left / right, ld - rd
                units = lu | ru
                factors = {key: factor / right for key, factor in lf.items()}
            if dimension not in (0, 1) or abs(value) > Decimal("1000000000"):
                raise ValueError("费用表达式的单位或数值超出范围。")
            return value, dimension, factors, frozenset() if dimension else units
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            if node.func.id in ("min", "max") and 2 <= len(node.args) <= 4:
                values = [visit(arg) for arg in node.args]
                if len({row[1] for row in values}) != 1:
                    raise ValueError("比较项的计量单位不同。")
                units = frozenset()
                for row in values:
                    units = additive_units(units, row[3])
                selected = (min if node.func.id == "min" else max)(values, key=lambda row: row[0])
                return (*selected[:3], units)
            if node.func.id == "ceil" and len(node.args) == 1:
                value, dimension, _, units = visit(node.args[0])
                if dimension:
                    raise ValueError("只能对计费次数向上取整，不能改写金额。")
                return value.to_integral_value(rounding=ROUND_CEILING), 0, {}, units
        raise ValueError("费用表达式包含未允许的操作或未知变量。")

    with localcontext() as ctx:
        ctx.prec = 40
        value, dimension, factors, _ = visit(tree.body)
    if dimension != 1 or value < 0 or value > Decimal("1000000000"):
        raise ValueError("表达式必须得到范围内的非负金额。")
    return (value, used, factors) if with_factors else (value, used)
