"""Execute model-proposed arithmetic using cited inputs, without pricing rules.

The model owns the meaning of a time period, a quantity, and an applicable
policy. This tool checks the supplied references, monetary values/currencies,
and a small arithmetic grammar. It cannot certify policy applicability.
"""

import ast
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import re
import unicodedata

from evidence_scope import source_quote


MAX_PLANS = 6
MAX_INPUTS = 20
MAX_EXPRESSION = 512
MAX_NODES = 120
MAX_DEPTH = 24
MAX_VALUE = Decimal("1000000000000000")
DECIMAL_TEXT = re.compile(r"[+-]?(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,12})?\Z")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}\Z")
SCALARS = {"month", "year", "count", "percent", "number", "day", "week", "hour"}
CURRENCY_ALIASES = {
    "CNY": ("CNY", "RMB", "人民币", "元", "¥", "￥"),
    "USD": ("USD", "US$", "$", "美元", "美金"),
    "EUR": ("EUR", "€", "欧元"), "GBP": ("GBP", "£", "英镑"),
    "JPY": ("JPY", "日元", "円"), "KRW": ("KRW", "韩元", "₩"),
    "HKD": ("HKD", "HK$", "港元", "港币"),
    "TWD": ("TWD", "NT$", "新台币", "新臺幣"),
    "CAD": ("CAD", "CA$", "加拿大元", "加元"),
    "AUD": ("AUD", "AU$", "澳元"), "SGD": ("SGD", "S$", "新加坡元"),
    "INR": ("INR", "₹", "印度卢比"),
}
AMOUNT = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
SYMBOL_CURRENCY = {alias: currency for currency, aliases in CURRENCY_ALIASES.items() for alias in aliases}
# ISO-style codes are accepted when explicitly stated in the source. Symbols
# have deliberately fixed meanings; the tool never guesses an exchange rate.
SYMBOL = "|".join(re.escape(alias) for alias in sorted(SYMBOL_CURRENCY, key=len, reverse=True))
MONEY = re.compile(rf"(?<![A-Za-z0-9])(?P<prefix>{SYMBOL}|[A-Z]{{3}})\s*(?:[$¥￥€£]\s*)?(?P<amount>{AMOUNT})(?![0-9]|[.,][0-9])|(?<![A-Za-z0-9.])(?P<amount_after>{AMOUNT})\s*(?P<suffix>{SYMBOL}|[A-Z]{{3}})(?![A-Za-z])", re.I)


class CalculationError(ValueError):
    pass


@dataclass(frozen=True)
class Number:
    value: Decimal
    currency: str = ""


def decimal_value(text):
    if not isinstance(text, str) or not DECIMAL_TEXT.fullmatch(text):
        raise CalculationError("数值须为有限长度的十进制字符串。")
    value = Decimal(text)
    if abs(value) > MAX_VALUE:
        raise CalculationError("数值超出本次计算范围。")
    return value


def currency_for(alias):
    for symbol, currency in SYMBOL_CURRENCY.items():
        if symbol.casefold() == alias.casefold():
            return currency
    return alias.upper()


def monetary_tokens(text):
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    tokens = set()
    for match in MONEY.finditer(text):
        currency = currency_for(match["prefix"] or match["suffix"])
        tokens.add((currency, Decimal((match["amount"] or match["amount_after"]).replace(",", ""))))
    return tokens


def unit_of(unit):
    if not isinstance(unit, str):
        raise CalculationError("请明确数值单位。")
    if unit in SCALARS:
        return unit, ""
    if re.fullmatch(r"[A-Z]{3}", unit):
        return unit, unit
    raise CalculationError("单位须为币种代码或明确的数量单位。")


def correction_aliases(quote, registry, question):
    """Resolve a user-quote alias back to overlapping pending corrections.

    Allow containment and whitespace restoration, then check partial overlap
    by position in the current question. An attachment's longer correction can
    also contain the exact user-quoted fragment.
    """
    text, needle = "".join(question.split()), "".join(quote.split())
    matches = []
    for reference, entry in registry.items():
        source = entry.get("source", {}) if isinstance(entry, dict) else {}
        if (not isinstance(reference, str) or not re.fullmatch(r"R[1-9][0-9]*", reference)
                or not isinstance(source, dict) or not source.get("requires_review")
                or source.get("provenance") != "user_correction"
                or source.get("validity") in ("historical_observation", "superseded")):
            continue
        for original in (source.get("quote", ""), source.get("scope_quote", "")):
            if not isinstance(original, str) or not original.strip():
                continue
            evidence = "".join(original.split())
            if needle in evidence or evidence in needle:
                matches.append((reference, source, original))
                break
            start = text.find(needle)
            overlapping = False
            while start >= 0:
                # This lower bound excludes occurrences ending before the input.
                position = text.find(evidence, max(0, start - len(evidence) + 1))
                if 0 <= position < start + len(needle):
                    overlap = text[max(start, position):min(start + len(needle), position + len(evidence))]
                    if any(character.isalnum() for character in overlap):
                        overlapping = True
                        break
                start = text.find(needle, start + 1)
            if overlapping:
                matches.append((reference, source, original))
                break
    return matches


def checked_input(item, registry, question, completed):
    if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not NAME.fullmatch(item["name"]):
        raise CalculationError("计算输入名称无效。")
    value = decimal_value(item.get("value"))
    unit, currency = unit_of(item.get("unit"))
    quote, reference = item.get("quote"), item.get("source_id")
    if isinstance(reference, str) and reference.startswith("C"):
        previous = completed.get(reference)
        if previous is None:
            raise CalculationError("只能引用本批次此前已完成的计算；失败、待确认或尚未执行的结果不可引用。")
        actual = decimal_value(previous["result"])
        if value != actual or unit != previous["unit"]:
            raise CalculationError("计算引用的数值或单位与工具实际结果不一致。")
        # Never treat a model-written quote as evidence of a derived amount.
        # Keep a bounded chain of result IDs instead of recursively copying
        # previous input trees (which could grow exponentially).
        chain = [*previous.get("calculation_ids", []), reference]
        return item["name"], Number(actual, currency), reference, False, {
            "name": item["name"], "value": previous["result"], "unit": previous["unit"],
            "source_id": reference, "quote": f"{reference} 计算结果：{previous['result']} {previous['unit']}",
            "source_ids": list(previous["source_ids"]), "calculation_ids": chain,
        }
    if not isinstance(quote, str) or not 0 < len(quote.strip()) <= 500 or "[…]" in quote:
        raise CalculationError("每个输入都需要连续的原文引用。")
    quote = quote.strip()
    if reference == "user":
        source = {}
        originals = [question]
    elif isinstance(reference, str) and reference in registry:
        entry = registry[reference]
        source = entry.get("source", {}) if isinstance(entry, dict) else None
        if not isinstance(source, dict):
            raise CalculationError("计算所需的原文来源不可用。")
        if source.get("validity") in ("historical_observation", "superseded"):
            raise CalculationError("计算引用了已失效的依据。")
        originals = [source.get("quote", ""), source.get("scope_quote", "")]
    else:
        raise CalculationError("计算引用了不存在的来源。")
    recovered = next((found for text in originals if isinstance(text, str)
                      for found in [source_quote(text, quote)] if found is not None), None)
    if recovered is None:
        raise CalculationError("计算输入的引文与来源不一致。")
    if currency and (currency, value) not in monetary_tokens(recovered):
        raise CalculationError("金额或币种与所引原文不一致；不能自动换汇。")
    aliases = correction_aliases(recovered, registry, question) if reference == "user" else []
    if aliases:
        # A correction cannot bypass confirmation by relabelling the same text
        # as a user assumption. Canonical IDs also keep it out of user-input
        # carry-over and make the actual pending evidence available to the UI.
        reference, source, recovered = aliases[0]
    # Quantity conversions (e.g. half a year -> six months) are model judgments,
    # intentionally not governed by a catalogue of natural-language patterns.
    pending = bool(source.get("requires_review") and (
        source.get("method") in ("模型读图", "模型读文档") or source.get("provenance") == "user_correction"))
    original = {
        "name": item["name"], "value": str(value), "unit": unit,
        "source_id": reference, "quote": recovered,
    }
    if aliases:
        original["source_ids"] = [identifier for identifier, _, _ in aliases]
    return item["name"], Number(value, currency), reference, pending, original


def calculate(expression, values):
    if not isinstance(expression, str) or not 0 < len(expression) <= MAX_EXPRESSION:
        raise CalculationError("计算表达式为空或过长。")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        raise CalculationError("表达式只支持变量、加减乘除和括号。") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalculationError("计算步骤过多。")
    used = set()

    def evaluate(node, depth=0):
        if depth > MAX_DEPTH:
            raise CalculationError("计算嵌套过深。")
        if isinstance(node, ast.Name):
            if node.id not in values:
                raise CalculationError("表达式使用了没有来源的输入。")
            used.add(node.id)
            return values[node.id]
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            literal = ast.get_source_segment(expression.strip(), node)
            value = decimal_value(literal)
            if value not in (Decimal(0), Decimal(1), Decimal(100)):
                raise CalculationError("除0、1、100外，数值必须通过带引用的输入提供。")
            return Number(value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = evaluate(node.operand, depth + 1)
            return Number(value.value if isinstance(node.op, ast.UAdd) else -value.value, value.currency)
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            raise CalculationError("表达式只支持变量、加减乘除和括号，不执行代码。")
        left, right = evaluate(node.left, depth + 1), evaluate(node.right, depth + 1)
        currency = left.currency or right.currency
        if isinstance(node.op, (ast.Add, ast.Sub)):
            if left.currency != right.currency:
                # The additive zero is unit-neutral; adding an arbitrary count
                # or a percentage directly to a price is not valid arithmetic.
                if not ((not left.currency and left.value == 0) or (not right.currency and right.value == 0)):
                    raise CalculationError("相加减的数值必须使用相同币种和金额单位。")
            value = left.value + right.value if isinstance(node.op, ast.Add) else left.value - right.value
        elif isinstance(node.op, ast.Mult):
            if left.currency and right.currency:
                raise CalculationError("不能把两个金额相乘。")
            value = left.value * right.value
        else:
            if right.value == 0:
                raise CalculationError("不能除以零。")
            if right.currency:
                if left.currency != right.currency:
                    raise CalculationError("除数为金额时，分子必须是相同币种的金额。")
                currency = ""
            value = left.value / right.value
        if not value.is_finite() or abs(value) > MAX_VALUE:
            raise CalculationError("计算结果超出本次计算范围。")
        return Number(value, currency)

    with localcontext() as context:
        context.prec = 40
        result = evaluate(tree.body)
    if used != set(values):
        raise CalculationError("计算输入与实际使用的变量不一致。")
    return result


def execute_plan(plan, registry, question, completed):
    identifier = plan.get("id")
    if not isinstance(identifier, str) or not re.fullmatch(r"C[1-9][0-9]?", identifier):
        raise CalculationError("计算编号无效。")
    label, purpose = plan.get("label"), plan.get("purpose")
    if not isinstance(label, str) or not 0 < len(label.strip()) <= 120 or not isinstance(purpose, str) or not 0 < len(purpose.strip()) <= 80:
        raise CalculationError("请给出简短的计算名称和用途。")
    assumptions = plan.get("assumptions")
    if not isinstance(assumptions, list) or len(assumptions) > 8 or any(not isinstance(s, str) or len(s) > 300 for s in assumptions):
        raise CalculationError("计算假设格式无效或过长。")
    inputs = plan.get("inputs")
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= MAX_INPUTS:
        raise CalculationError("每次计算需要1至20个带引用的输入。")
    unit, output_currency = unit_of(plan.get("unit"))
    values, references, dependencies, pending, checked = {}, [], [], False, []
    for item in inputs:
        name, value, reference, needs_review, original = checked_input(item, registry, question, completed)
        if name in values:
            raise CalculationError("计算输入名称重复。")
        values[name] = value
        source_ids = original.get("source_ids", [reference] if reference != "user" else [])
        for source_id in source_ids:
            if source_id not in references:
                references.append(source_id)
        for dependency in original.get("calculation_ids", []):
            if dependency not in dependencies:
                dependencies.append(dependency)
        pending |= needs_review
        checked.append(original)
    if len({value.currency for value in values.values() if value.currency}) > 1:
        raise CalculationError("同一次计算不能混用币种；请分别计算，不自动换汇。")
    result = calculate(plan.get("expression"), values)
    if result.currency != output_currency:
        raise CalculationError("输出单位与算式的金额单位不一致。")
    common = {"id": identifier, "label": label.strip(), "purpose": purpose.strip(),
              "expression": plan["expression"], "unit": unit, "assumptions": list(assumptions),
              "source_ids": references, "calculation_ids": dependencies, "inputs": checked}
    if pending:
        return {**common, "status": "needs_confirmation", "error": "请先确认本次计算引用的识别结果或更正内容。"}
    # Rounding is an explicit arithmetic property, not a subscription rule.
    # Preserve the pre-rounding value for audit and show the applied precision.
    precision = (0 if unit in ("JPY", "KRW") else 2) if output_currency else 10
    with localcontext() as context:
        context.prec = 40
        rounded = result.value.quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
    text = format(rounded, "f")
    if not output_currency:
        text = text.rstrip("0").rstrip(".") if "." in text else text
    return {**common, "status": "complete", "result": text,
            "unrounded_result": format(result.value, "f"), "decimal_places": precision,
            "rounding": "ROUND_HALF_UP"}


def execute_calculations(plans, registry, question):
    """Execute in order, permitting only verified results earlier in this batch.

    Derived inputs use the actual displayed (rounded) result and its exact unit.
    A failed dependency never triggers retries, reordering, or an invented sum.
    """
    if not isinstance(plans, list) or len(plans) > MAX_PLANS:
        return [{"id": "", "status": "error", "error": "每轮最多提交6项计算。"}]
    if not isinstance(registry, dict) or not isinstance(question, str):
        return [{"id": "", "status": "error", "error": "计算所需的原文来源不可用。"}]
    identifiers = Counter(plan.get("id") for plan in plans if isinstance(plan, dict) and isinstance(plan.get("id"), str))
    results, completed = [], {}
    for plan in plans:
        identifier = plan.get("id", "") if isinstance(plan, dict) else ""
        try:
            if not isinstance(plan, dict):
                raise CalculationError("计算请求格式无效。")
            if isinstance(identifier, str) and identifiers[identifier] > 1:
                raise CalculationError("计算编号重复。")
            result = execute_plan(plan, registry, question, completed)
            results.append(result)
            if result["status"] == "complete":
                completed[identifier] = result
        except (CalculationError, InvalidOperation, TypeError, KeyError, RecursionError, OverflowError) as error:
            # Do not expose Python internals or accidentally return a result
            # when validation failed. Public error messages are bounded text.
            message = str(error) if isinstance(error, CalculationError) else "计算请求无效，未生成结果。"
            results.append({"id": identifier if isinstance(identifier, str) else "", "status": "error", "error": message})
    return results
