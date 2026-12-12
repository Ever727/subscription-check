"""Execute model-proposed arithmetic using cited inputs, without pricing rules.

The model selects applicable terms and a formula. Check cited values, explicit
units and the distinction between an equivalent rate and a payment. These
checks do not certify every interpretation of a policy.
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
TIME_UNITS = frozenset(("month", "year", "week", "day", "hour"))
SCALARS = TIME_UNITS | {"count", "percent", "number"}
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
# Known symbols may vary in case. Keep the wider ISO-style fallback uppercase,
# or ordinary English words in "for 3 months" and "pay 20 USD" become money.
CURRENCY = rf"(?i:{SYMBOL})|[A-Z]{{3}}"
MONEY = re.compile(rf"(?<![A-Za-z0-9])(?P<prefix>{CURRENCY})\s*(?:[$¥￥€£]\s*)?(?P<amount>{AMOUNT})(?![0-9]|[.,][0-9])|(?<![A-Za-z0-9.])(?P<amount_after>{AMOUNT})\s*(?P<suffix>{CURRENCY})(?![A-Za-z])")


class CalculationError(ValueError):
    pass


@dataclass(frozen=True)
class Number:
    value: Decimal
    currency: str = ""
    basis: str = ""
    period: bool = False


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


# Check dimensions in the cited fragment independently of the model's choice
# of pricing tiers. Only convert units whose relation is exact.
WORD_NUMBERS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))
WORD_NUMBERS.update({"half": Decimal("0.5"), "半": Decimal("0.5"), "两": 2, "兩": 2})
CN_DIGITS = "零一二三四五六七八九"
QUANTITY_NUMBER = rf"(?:\d{{1,16}}(?:\.\d{{1,12}})?|[零〇一二两兩三四五六七八九十百千]{{1,12}}|半|\b(?:{'|'.join(WORD_NUMBERS)})\b)"
UNIT_LABELS = {
    "month": r"(?:个|個)?月|months?\b", "year": r"年|years?\b",
    "week": r"(?:个|個)?(?:周|週|星期)|weeks?\b", "day": r"天|日|days?\b",
    "hour": r"(?:个|個)?(?:小时|小時)|hours?\b|hrs?\b",
    "count": r"(?:个|個|名|位)?(?:人|用户|用戶|席位|账号|帳號|账户|团队|成员|设备|次(?!性)|份|件)|(?:people|persons?|users?|members?|seats?|accounts?|teams?|devices?|copies|units?)\b",
    "percent": r"%|per\s*cent\b",
}
QUANTITY_UNIT = "|".join(f"(?P<{unit}>{labels})" for unit, labels in UNIT_LABELS.items())
QUANTITY = re.compile(
    rf"(?<![A-Za-z0-9.])(?P<start>{QUANTITY_NUMBER})\s*(?:a\s+)?"
    rf"(?:(?P<separator>[-–—~至到]|或(?:者)?|[、与和]|or|and|vs\.?)\s*(?P<end>{QUANTITY_NUMBER})\s*)?(?:{QUANTITY_UNIT})",
    re.I)


def parse_quantity(token):
    token = token.casefold()
    if token in WORD_NUMBERS:
        return Decimal(WORD_NUMBERS[token])
    if token[0].isdigit():
        return Decimal(token)
    value, current = 0, 0
    for char in token.replace("〇", "零").replace("两", "二").replace("兩", "二"):
        if char in CN_DIGITS:
            current = current * 10 + CN_DIGITS.index(char)
        else:
            value += (current or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            current = 0
    return Decimal(value + current)


def quantities(text):
    """Explicit magnitudes, inclusive period ranges and exact unit conversions."""
    text = unicodedata.normalize("NFKC", text)
    values = {unit: set() for unit in UNIT_LABELS}
    for match in QUANTITY.finditer(text):
        unit = match.lastgroup
        start = parse_quantity(match["start"])
        if unit == "year" and re.match(r"\s*(?:半|and a half\b)", text[match.end():], re.I):
            start += Decimal("0.5")
        values[unit].add(start)
        if match["end"]:
            end = parse_quantity(match["end"])
            values[unit].add(end)
            if unit in TIME_UNITS and match["separator"] in "-–—~至到" and end >= start:
                values[unit].add(end - start + 1)
        elif text[max(0, match.start()-5):match.start()].rstrip().endswith("第") and text[match.end():].lstrip().startswith(("起", "开始")):
            # “第 5 个月起” also identifies the four preceding periods.
            values[unit].add(start - 1)
    for match in re.finditer(rf"百分之\s*({QUANTITY_NUMBER})", text):
        values["percent"].add(parse_quantity(match[1]))
    if re.search(r"首月|第一个月|\bfirst month\b", text, re.I):
        values["month"].add(Decimal(1))
    if re.search(r"\ba year and a half", text, re.I):
        values["year"].add(Decimal("1.5"))
    for match in re.finditer(rf"({QUANTITY_NUMBER})\s*(?:年|years?\b)\s*(?:and\s+|零)?({QUANTITY_NUMBER})\s*(?:个?月|months?\b)", text, re.I):
        values["month"].add(parse_quantity(match[1]) * 12 + parse_quantity(match[2]))
    values["month"].update(n * 12 for n in values["year"])
    values["year"].update(n / 12 for n in values["month"] if n % 12 == 0)
    values["day"].update(n * 7 for n in values["week"])
    values["hour"].update(n * 24 for n in values["day"])
    return values


def check_quantity(value, unit, quote, user_condition, months, question):
    stated = quantities(quote)
    candidates = stated.get(unit, set()) if unit != "number" else set().union(*stated.values())
    bare_number = re.fullmatch(QUANTITY_NUMBER, unicodedata.normalize("NFKC", quote), re.I)
    if bare_number:
        candidates.add(parse_quantity(bare_number[0]))
    if candidates and value not in candidates:
        raise CalculationError("计算数量或时长与所引原文不一致。请引用实际输入，派生数量请写进算式。")
    if user_condition and unit == "month" and months and months != value:
        # Different scenarios can intentionally be priced in the same request.
        selected = quantities(question)["month"]
        if not (value in selected and len(selected) > 1):
            raise CalculationError("计算所用时长与本次选定期间不一致。请核对本轮使用时长。")
    if not candidates and unit in TIME_UNITS | {"count"}:
        # An explicit quantity in a different dimension cannot stand in for
        # this one. Generic rates and periods with no written number (e.g.
        # “per year”) remain the model's semantic responsibility.
        if any(stated.values()) and not (unit == "month" and value == 12 and ANNUAL.search(quote)):
            raise CalculationError("数量单位与所引原文不一致。请分别引用对应人数和时间单位。")


ANNUAL = re.compile(r"年付|按年|年缴|年繳|全年|年度|每年|年费|年費|\bannual(?:ly)?\b|\byearly\b|(?:per|/)\s*year\b", re.I)
MONTHLY = re.compile(r"每月|月均|月价|月付|月費|月费|元/月|monthly\b|(?:per|/)\s*(?:month|mo)\b", re.I)
EQUIVALENT = re.compile(r"折合|折算|摊销|分摊|均摊|摊到|月均|相当于|equivalent|works? out to|amorti[sz]|averag|pro[- ]?rat", re.I)
PAYMENT = re.compile(r"实际(?:支付|付款|扣款|扣费|支出|应付)|实付|应付|需(?:要)?(?:支付|付款)|(?:按月|每月)(?:支付|付款)|扣款|扣费|cash_due|actual(?:ly)?\s+(?:pay|paid|charged|cost)|charged|amount due|payment due|you pay|you(?:'ll| will)? pay", re.I)
NEGATED_PAYMENT = re.compile(r"(?:并非|不是|并不|不|不能|不可|无需|不代表|不等于|不能作为|并不等于|并非按|not|never|isn['’]t|won['’]t|cannot)(?:\s+(?:an?|the|be|your))?\s*$", re.I)


def affirmed_payment(text):
    return any(not NEGATED_PAYMENT.search(text[:m.start()]) for m in PAYMENT.finditer(text))


def validate_advertised_prices(text, sources):
    """A directly quoted annual equivalent also cannot become a monthly charge."""
    if not affirmed_payment(text):
        return
    for clause in re.split(r"[，。；;!\n]|,(?!\d{3}(?!\d))|\.(?=\s|$)", text):
        if not affirmed_payment(clause):
            continue
        for currency, value in monetary_tokens(clause):
            bases = set()
            for source in sources:
                quote = source.get("quote", "")
                for fragment in re.split(r"[。；;\n]|\.(?=\s|$)", quote):
                    if (currency, value) in monetary_tokens(fragment):
                        bases.add(price_basis(fragment, source, currency, value))
            if bases == {"amortized"}:
                raise CalculationError("所引条款仅给出年付折合价，不能声称按该金额实际扣款。")


def validate_calculation_reply(text, refs, calculations):
    """Reject contradictory scalar or payment claims about a cited result."""
    if not calculations:
        return
    amounts = monetary_tokens(text)
    results = [item for item in calculations if item.get("status") == "complete" and item.get("id") in refs
               and (item.get("unit"), Decimal(item["result"])) in amounts]
    if not results:
        return
    clauses = re.split(r"[，。；;!\n]|,(?!\d{3}(?!\d))|\.(?=\s|$)", text)
    for result in results:
        amount = (result["unit"], Decimal(result["result"]))
        linked = [clause for clause in clauses if amount in monetary_tokens(clause)]
        if result.get("billing_basis") == "amortized":
            # A separate clause may correctly state the actual annual bill.
            # Require an explicit qualifier when presenting the equivalent.
            for clause in linked:
                if affirmed_payment(clause):
                    raise CalculationError("折算结果不能写成实际支付金额。")
            if not EQUIVALENT.search(text):
                raise CalculationError("年付折算结果需要说明折合或摊销口径。")
        # Multiple estimates and separate promotional tiers can legitimately
        # mention several durations. Only reject a direct, unambiguous mismatch.
        if len(results) > 1 and (len(linked) != 1 or len(monetary_tokens(linked[0])) != 1):
            continue
        stated = quantities(text if len(results) == 1 else linked[0])
        for unit in TIME_UNITS | {"count"}:
            if not stated[unit]:
                continue
            inputs = [item for item in result.get("inputs", []) if item.get("unit") == unit]
            if len(inputs) == 1 and inputs[0].get("user_condition") and Decimal(inputs[0]["value"]) not in stated[unit]:
                raise CalculationError("回答中的时长或数量与已核验的计算输入不一致。")


def price_basis(quote, source, currency, value):
    """Tie a unit price to its own billing clause, not a neighbouring offer."""
    full = source.get("quote", "")
    if quote in full:
        clauses = re.split(r"[。；;\n]", full)
        matching = [clause for clause in clauses if quote in clause]
        if len(matching) == 1:
            quote = matching[0]
    context = quote + " " + source.get("scope_quote", "")
    if not ANNUAL.search(context):
        return ""
    parts = re.split(r"[,，、()（）](?!\d{3}(?!\d))", quote)
    own = [part for part in parts if (currency, value) in monetary_tokens(part)]
    fragment = own[0] if len(own) == 1 else quote
    if MONTHLY.search(fragment) and (EQUIVALENT.search(fragment)
                                     or re.search(r"按年(?:一次性?)?(?:收|付费|计费|支付|扣)|billed (?:annually|yearly)", context, re.I)
                                     or len(monetary_tokens(context)) == 1):
        return "amortized"
    return "annual" if ANNUAL.search(fragment) or not MONTHLY.search(fragment) else ""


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


def checked_input(item, registry, question, completed, months):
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
        return item["name"], Number(actual, currency, previous.get("billing_basis", ""), unit in TIME_UNITS), reference, False, {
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
    user_condition = reference == "user" or "user_request" in registry.get(reference, {}).get("fields", [])
    basis = ""
    if currency:
        basis = price_basis(recovered, source or {"quote": question}, currency, value)
    else:
        check_quantity(value, unit, recovered, user_condition, months, question)
    pending = bool(source.get("requires_review") and (
        source.get("method") in ("模型读图", "模型读文档") or source.get("provenance") == "user_correction"))
    original = {
        "name": item["name"], "value": str(value), "unit": unit,
        "source_id": reference, "quote": recovered,
    }
    if user_condition and not currency:
        original["user_condition"] = True
    if aliases:
        original["source_ids"] = [identifier for identifier, _, _ in aliases]
    return item["name"], Number(value, currency, basis, unit in TIME_UNITS), reference, pending, original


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
            return Number(value.value if isinstance(node.op, ast.UAdd) else -value.value, value.currency, value.basis, value.period)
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
        bases = {left.basis, right.basis}
        basis = ""
        if currency:
            if "amortized" in bases:
                basis = "amortized"
            elif "annual" in bases:
                basis = "annual"
                if (isinstance(node.op, ast.Div) and right.period
                        or isinstance(node.op, ast.Mult) and any(v.period and v.value % 1 for v in (left, right))):
                    basis = "amortized"
        return Number(value, currency, basis, (left.period or right.period) and not currency)

    with localcontext() as context:
        context.prec = 40
        result = evaluate(tree.body)
    if used != set(values):
        raise CalculationError("计算输入与实际使用的变量不一致。")
    # Render only checked names, numbers and operators. ast.unparse drops
    # comments and preserves precedence even for nested divisions.
    def substitute(match):
        value = values[match[0]].value
        number = format(value, "f")
        return f"({number})" if value < 0 else number
    formula = re.sub(r"\b[A-Za-z][A-Za-z0-9_]*\b", substitute, ast.unparse(tree))
    return result, formula.translate(str.maketrans({"*": "×", "/": "÷", "-": "−"}))


def execute_plan(plan, registry, question, completed, months):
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
        name, value, reference, needs_review, original = checked_input(item, registry, question, completed, months)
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
    result, formula = calculate(plan.get("expression"), values)
    if result.currency != output_currency:
        raise CalculationError("输出单位与算式的金额单位不一致。")
    common = {"id": identifier, "label": label.strip(), "purpose": purpose.strip(),
              "expression": plan["expression"], "unit": unit, "assumptions": list(assumptions),
              "source_ids": references, "calculation_ids": dependencies, "inputs": checked}
    if pending:
        return {**common, "status": "needs_confirmation", "error": "请先确认本次计算引用的识别结果或更正内容。"}
    if result.basis:
        common["billing_basis"] = result.basis
    if result.basis == "amortized" and any(affirmed_payment(text) for text in (label, purpose)):
        raise CalculationError("年付折算价不能作为实付金额。请改用实际账期价格，或仅计算并明确说明摊销。")
    # Rounding is an explicit arithmetic property, not a subscription rule.
    # Preserve the pre-rounding value for audit and show the applied precision.
    precision = (0 if unit in ("JPY", "KRW") else 2) if output_currency else 10
    with localcontext() as context:
        context.prec = 40
        rounded = result.value.quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
    text = format(rounded, "f")
    if not output_currency:
        text = text.rstrip("0").rstrip(".") if "." in text else text
    return {**common, "status": "complete", "result": text, "formula": formula,
            "unrounded_result": format(result.value, "f"), "decimal_places": precision,
            "rounding": "ROUND_HALF_UP"}


def execute_calculations(plans, registry, question, *, months=None):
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
            result = execute_plan(plan, registry, question, completed, months)
            results.append(result)
            if result["status"] == "complete":
                completed[identifier] = result
        except (CalculationError, InvalidOperation, TypeError, KeyError, RecursionError, OverflowError) as error:
            # Do not expose Python internals or accidentally return a result
            # when validation failed. Public error messages are bounded text.
            message = str(error) if isinstance(error, CalculationError) else "计算请求无效，未生成结果。"
            results.append({"id": identifier if isinstance(identifier, str) else "", "status": "error", "error": message})
    return results
