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

    def visit(node):
        if isinstance(node, ast.Name) and node.id in inputs:
            used.add(node.id)
            item = inputs[node.id]
            money = item["unit"] == "money"
            return decimal_value(item["value"]), int(money), {node.id: Decimal(1)} if money else {}
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value in (0, 1):
            return Decimal(node.value), 0, {}
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, ld, lf = visit(node.left)
            right, rd, rf = visit(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                if ld != rd:
                    raise ValueError("不能将金额与月份或数量直接相加减。")
                value, dimension = (left + right if isinstance(node.op, ast.Add) else left - right), ld
                sign = 1 if isinstance(node.op, ast.Add) else -1
                factors = {key: lf.get(key, 0) + sign * rf.get(key, 0) for key in lf.keys() | rf.keys()}
            elif isinstance(node.op, ast.Mult):
                value, dimension = left * right, ld + rd
                factors = {key: factor * (right if ld else left) for key, factor in (lf if ld else rf).items()}
            else:
                if not right:
                    raise ValueError("费用表达式不能除以零。")
                if rd:
                    raise ValueError("费用表达式不能以金额作除数。")
                value, dimension = left / right, ld - rd
                factors = {key: factor / right for key, factor in lf.items()}
            if dimension not in (0, 1) or abs(value) > Decimal("1000000000"):
                raise ValueError("费用表达式的单位或数值超出范围。")
            return value, dimension, factors
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            if node.func.id in ("min", "max") and 2 <= len(node.args) <= 4:
                values = [visit(arg) for arg in node.args]
                if len({unit for _, unit, _ in values}) != 1:
                    raise ValueError("比较项的计量单位不同。")
                return (min if node.func.id == "min" else max)(values, key=lambda row: row[0])
            if node.func.id == "ceil" and len(node.args) == 1:
                value, dimension, _ = visit(node.args[0])
                if dimension:
                    raise ValueError("只能对计费次数向上取整，不能改写金额。")
                return value.to_integral_value(rounding=ROUND_CEILING), 0, {}
        raise ValueError("费用表达式包含未允许的操作或未知变量。")

    with localcontext() as ctx:
        ctx.prec = 40
        value, dimension, factors = visit(tree.body)
    if dimension != 1 or value < 0 or value > Decimal("1000000000"):
        raise ValueError("表达式必须得到范围内的非负金额。")
    return (value, used, factors) if with_factors else (value, used)
