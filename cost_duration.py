"""Historical duration/quantity parsing for explicit legacy cost plans only.

Production duration intent is model-led in duration.py. This module preserves
the earlier compatibility contract without adding its grammar to that path.
"""

import re
import unicodedata


DIGITS = "零一二三四五六七八九"
MONTH_NUMBERS = {str(n): n for n in range(1, 25)}
MONTH_NUMBERS.update({DIGITS[n]: n for n in range(1, 10)})
MONTH_NUMBERS.update({"十" + (DIGITS[n - 10] if n > 10 else ""): n for n in range(10, 20)})
MONTH_NUMBERS.update({"二十" + (DIGITS[n - 20] if n > 20 else ""): n for n in range(20, 25)})
MONTH_NUMBERS["两"] = 2
COUNT = r"(?P<count>[0-9零一二两三四五六七八九十]+)\s*(?:个)?月"
REQUESTS = [
    re.compile(r"(?:请)?(?:帮我|给我)?\s*按\s*" + COUNT + r"(?:的)?(?:费用)?(?:示例)?(?:来)?(?:计算|测算|算)(?:一下)?(?:订阅费用|费用|总费用|总价|成本)?"),
    re.compile(r"(?:请)?(?:帮我|给我)?(?:计算|测算|算)(?:一下)?\s*" + COUNT + r"(?:的)?(?:订阅费用|费用|总费用|总价|成本)"),
    re.compile(r"(?:我)?(?:只)?(?:想|打算|计划)(?:要)?(?:使用|用|订阅)\s*" + COUNT),
]
# Only strip an unambiguous follow-on calculation request or courtesy.
# Conditions, negations and alternative durations must remain part of the clause.
REQUEST_TAIL = re.compile(
    r"[,，]\s*(?:(?:请)?(?:帮我|给我)?(?:计算|测算|算)(?:一下)?(?:费用|总费用|总价|成本)"
    r"|总共多少钱|可以吗|行吗|好吗|谢谢)\s*[？?]?$"
)
# A calculation request can follow a short account-state or cost-check preface.
# Match only complete, known prefaces rather than splitting arbitrary commas:
# conditions, negations and alternative durations must still block acceptance.
REQUEST_PREFACE = re.compile(
    r"^(?:(?:我)?(?:(?:还)?(?:没|未)(?:有)?(?:开通|订阅)|(?:已经|已)(?:开通|订阅)(?:了)?)"
    r"|(?:我)?(?:想|希望)?(?:先)?(?:核对|了解|看|看看)(?:订阅)?(?:的)?(?:费用|总费用|总价|成本))"
    r"\s*[,，]\s*"
)
QUOTED = re.compile(r'```.*?(?:```|$)|~~~.*?(?:~~~|$)|`[^`\n]*`|“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"]*(?:"|$)', re.S)
# Accept an explicit cost scenario as well as a terse imperative. Keep the
# entire clause anchored: arbitrary conditions, alternatives and pasted prose
# must not become calculation requests just because they contain a month count.
COST_END = r"(?:(?:请)?(?:帮我|给我)?(?:从首期开始)?(?:一共|总共)?(?:计算|测算|算)(?:一下)?(?:总费用|费用|总价|成本)(?:是多少)?|(?:从首期开始)?(?:一共|总共)?多少钱|(?:总费用|总价|成本)(?:是多少|多少钱)|(?:请)?说明能否确定总价)"
COST_SUFFIX = re.compile(r"[,，、]\s*" + COST_END + r"(?:[,，]?\s*并(?:解释|说明)(?:续费和取消条件|取消和续费条件))?[？?]?$")
SCENARIO = re.compile(r"(?:那|那么)?(?:如果)?(?:我)?只?(?:使用|用|订阅)\s*" + COUNT + r"[,，、]\s*" + COST_END + r"[？?]?")


def requested_months(clause):
    clause = unicodedata.normalize("NFKC", clause).strip()
    scenario = SCENARIO.fullmatch(clause)
    if scenario:
        return MONTH_NUMBERS.get(scenario["count"])
    clause = re.sub(r"^(?:那|那么|现在)\s*", "", clause)
    clause = REQUEST_TAIL.sub("", clause).strip()
    while REQUEST_PREFACE.match(clause):
        clause = REQUEST_PREFACE.sub("", clause, count=1)
    clause = COST_SUFFIX.sub("", clause).strip()
    # “按三个月、从首期开始算，总费用是多少？”
    clause = re.sub(r"[,，、]?从首期开始算$", "算", clause)
    for pattern in REQUESTS:
        match = pattern.fullmatch(clause)
        if match:
            return MONTH_NUMBERS.get(match["count"])
    return None


def _mask(text):
    # Preserve offsets as well as boundaries; quotes must be continuous original text.
    return re.sub(r"[^\n\r]", "\ufff0", text)


SECTION = re.compile(
    r"(?P<request>(?:我的请求|我的问题|用户请求|计算请求)\s*[:：])"
    r"|(?P<comment>(?:我|本人)(?:不知道|不确定|想知道|想了解|想核对))"
    r"|(?P<material>【[^】\n]*(?:材料|条款|页面原文|页面文字)[^】\n]*】"
    r"|(?:以下(?:是)?|这是)?(?:材料|(?:模拟)?(?:订阅)?条款|页面(?:文字|原文)?|原文|引用|转述)"
    r"(?:如下|写着|显示|说)?\s*[:：])"
)
MONTH = re.compile(r"(?P<count>(?<!\d)[-+−]?\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百半]+)\s*(?:个)?月")
INTENT = re.compile(
    r"(?:按|使用|用|订阅|购买|开通|买|计算|测算|算|改为|改成|改到|选定|选择|选"
    r"|(?:计算|使用)?(?:时长|月数|期间)(?:为|是|改为|改成)?|以|就)\s*(?:一下|整整|为|是)?\s*$"
)
REPORTED = re.compile(r"朋友|他(?:说|想|计划|打算)|她(?:说|想|计划|打算)|客服|页面(?:写着|显示|说)|条款(?:写着|说明)|转述|曾经|之前|以前|原先|原来")
NEGATIVE = re.compile(r"不要|不想|不打算|不准备|不再|不按|不是|别按|别算|不能|无需|不用|并非|不选")
UNDECIDED = re.compile(r"或者|还是|或\s*(?=[0-9一二两三四五六七八九十])|尚未决定|还没决定|未决定|没选定|没想好|待定|是否合适|合不合适|如果便宜|便宜的话|左右|大概|大约|至少|至多|最多|以上|以下|[0-9一二两三四五六七八九十]+(?:个?月)?\s*(?:和|与|、|到|至|~|～|—|–|-)\s*[0-9一二两三四五六七八九十]+个?月")
CHANGE = re.compile(r"(?:改(?:为|成|按|用|到)|重新按|决定(?:按|用|选)|最终(?:按|用|选))")


def request_text(message):
    """Return only user request regions, with original offsets intact."""
    text = QUOTED.sub(lambda m: _mask(m[0]), message)
    material = False
    inline_material = False
    parts = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith(">"):
            parts.append(_mask(line))
            continue
        start = 0
        for marker in SECTION.finditer(line):
            if marker.lastgroup == "comment" and not (material and inline_material):
                continue
            parts.append(_mask(line[start:marker.start()]) if material else line[start:marker.start()])
            parts.append(marker[0] if marker.lastgroup == "comment" else _mask(marker[0]))
            material = marker.lastgroup == "material"
            if material:
                # Inline pasted prose may be followed by the user's explicit
                # first-person question. A block heading never permits this.
                inline_material = bool(line[:marker.start()].strip()) and not marker[0].startswith("【")
            start = marker.end()
        parts.append(_mask(line[start:]) if material else line[start:])
    return "".join(parts)


def user_requests(message):
    """Strict legacy fallback, independent of model-proposed evidence."""
    for clause in re.split(r"(?<=[。；;！!？?\n])", request_text(message)):
        clause = clause.strip(" \t\r\n\ufff0").rstrip("。；;！!")
        months = requested_months(clause)
        if months is not None:
            yield months, clause


def _number(text):
    text = unicodedata.normalize("NFKC", text)
    if re.fullmatch(r"-?\d+", text):
        return int(text) if len(text) <= 6 else None
    if text in MONTH_NUMBERS:
        return MONTH_NUMBERS[text]
    # Parse unsupported integer months too, so they suspend an older duration.
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", text):
        tens, ones = text.split("十")
        return (DIGITS.index(tens) if tens else 1) * 10 + (DIGITS.index(ones) if ones else 0)
    return None


def _result(status, source, quote, candidates, reason, months=None, **extra):
    return {"status": status, "source": source, "quote": quote, "candidate_months": candidates,
            "reason": reason, "months": months, **extra}


def resolve_duration(plan, message, previous=None, *, diagnostics=None):
    """Model extraction is authoritative only after literal and context checks.

    No sentence-template requirement is imposed on valid model evidence. The
    old templates are only a recovery path when the model misses the request.
    """
    previous = previous or {}
    diagnostics = diagnostics if diagnostics is not None else []
    old = previous.get("duration_resolution") or {}
    text = request_text(message)
    proposed, quote = plan.get("months"), plan.get("duration_quote")
    bare = text.strip().rstrip("。！!？?")
    answering = bool(old.get("awaiting_reply")) and MONTH.fullmatch(unicodedata.normalize("NFKC", bare))
    entries = []
    for sentence in re.split(r"(?<=[。；;！!？?\n])", text):
        sentence = sentence.strip(" \t\r\n\ufff0")
        normalized = unicodedata.normalize("NFKC", sentence)
        # NFKC can change string length. Locate quotes on the raw text below;
        # normalization is used only for number/context recognition here.
        scenario = SCENARIO.fullmatch(normalized.strip().rstrip("。！!")) is not None
        tentative = bool(UNDECIDED.search(normalized)) or bool(re.search(r"(?<!可以)(?<!行)(?<!好)吗[？?]?$", normalized.strip()))
        conditional = bool(re.search(r"如果|假如|假设|若|的话", normalized)) and not scenario
        bare_options = bool(re.match(r"\s*[0-9一二两三四五六七八九十]+(?:个?月)?\s*(?:或|还是|和|与|、|到|至|~|～|—|–|-)", normalized))
        for match in MONTH.finditer(normalized):
            before = normalized[:match.start()]
            local = re.split(r"[,，、:：]", before)[-1]
            report_context = re.sub(r"(?:之前|原先|上次|当前)的?\s*$", "", local) if NEGATIVE.search(local) else local
            reported = bool(REPORTED.search(report_context))
            own_request = bool(re.search(r"我|请|改按|改为|改用|计划|打算|想", local))
            if not own_request and re.search(r"最低|最少|必须|优惠期|有效期|套餐要求|条款要求", local):
                reported = True
            intent_prefix = re.sub(r"(?:(?:大概|大约|至少|至多|最多|差不多)|(?:之前|原先|上次|当前)的?)\s*$", "", local)
            intent = bool(INTENT.search(intent_prefix)) or bool(answering) or bare_options
            if not intent and tentative:
                intent = bool(re.search(r"(?:按|用|改为|改成|计算|时长).*(?:或|或者|还是|和|与|到|至|~|～|—|–|-)$", local))
            if not intent:
                # A second option inherits the intent, but can never silently win.
                intent = bool(entries and re.search(r"或|还是", local))
            if reported or not intent:
                continue
            value = _number(match["count"])
            negated = bool(NEGATIVE.search(local)) or bool(re.search(r"[,，]\s*(?:先)?(?:不要|别|不用)(?:计算|算)", normalized[match.end():]))
            if (NEGATIVE.search(local) and re.search(r"(?:按|以)\s*$", local)
                    and re.match(r"\s*(?:来|进行)?\s*(?:摊销|分摊|折算)", normalized[match.end():])):
                # Rejecting amortization rejects a calculation basis, not the
                # independently selected usage duration. It cannot select a
                # duration by itself either.
                continue
            supported = type(value) is int and 1 <= value <= 24
            entries.append({"months": value, "quote": sentence.strip(),
                            "clear": supported and not (negated or tentative or conditional),
                            "negated": negated, "conditional": conditional, "tentative": tentative,
                            "supported": supported, "change": bool(CHANGE.search(local)),
                            "fallback": bool(answering) or requested_months(sentence.strip().rstrip("。；;！!")) == value
                                or requested_months(re.split(r"[,，]", sentence)[-1].strip().rstrip("。；;！!")) == value})

    # Explicit replacements override earlier requests/negations, never undecided options.
    effective = entries
    for index, entry in enumerate(entries):
        if entry["change"] and entry["clear"] and not any(e["tentative"] or e["conditional"] for e in entries[index:]):
            effective = entries[index:]
    candidates = list(dict.fromkeys(e["months"] for e in entries if e["months"] is not None))
    clear = [e for e in effective if e["clear"]]
    values = {e["months"] for e in clear}
    valid_model = False
    if type(proposed) is int and 1 <= proposed <= 24 and isinstance(quote, str) and quote.strip():
        # Exact raw substring, not normalized/fabricated evidence. It must also
        # remain in a request region after all material/quotation masking.
        quote_numbers = {_number(m["count"]) for m in MONTH.finditer(unicodedata.normalize("NFKC", quote))}
        valid_model = proposed in quote_numbers and any(
            e["months"] == proposed and quote in e["quote"] and quote in text for e in clear)
    if proposed is None and not quote:
        diagnostics.append({"stage": "not_extracted", "field": "months", "reason": "模型没有提取本轮请求的计算时长"})
    elif not valid_model:
        diagnostics.append({"stage": "rejected", "field": "months", "reason": "月份或连续引文未通过本轮请求、数字及上下文核验"})

    if effective and (len(values) > 1 or any(not e["clear"] for e in effective)):
        reason = "本轮时长尚未选定或带有条件。"
        if any(not e["supported"] for e in effective):
            reason = "本轮仅支持1–24个整数月，所提时长超出范围或不是整数月。"
        elif any(e["negated"] for e in effective):
            reason = "本轮否定了计算时长，尚未给出明确替代值。"
        diagnostics.append({"stage": "conflict", "field": "months", "reason": reason})
        return _result("needs_clarification", "user_request", "\n".join(dict.fromkeys(e["quote"] for e in effective)), candidates, reason)
    if len(values) == 1:
        selected = next(iter(values))
        fallback = next((e for e in clear if e["fallback"]), None)
        if valid_model or fallback:
            if not valid_model:
                diagnostics.append({"stage": "recovered", "field": "months", "reason": "已从本轮明确的用户请求恢复计算时长"})
            return _result("resolved", "model" if valid_model else "clarification_reply" if answering else "explicit_request",
                           quote if valid_model else fallback["quote"], [selected], "原话、整数月份及请求上下文核验通过。", selected)
        return _result("needs_clarification", "user_request", clear[0]["quote"], candidates, "本轮时长要求未取得可核验的模型提取，请明确本次计算期间。")
    # A change/negation without a replacement number must also suspend history.
    if re.search(r"不(?:再)?(?:按|用|沿用)(?:之前|上次|上一轮|原先|当前)(?:的)?(?:时长|月份|月数|期间|算)"
                 r"|(?:时长|月数|计算期间)(?:还|尚)?(?:不确定|没决定|要改|改一下|重新选)"
                 r"|(?:按|用|使用|改为|改按|改用|计算)\s*(?:半年|\d+\s*(?:天|年))", text):
        return _result("needs_clarification", "user_request", text.strip(), [], "本轮正在修改计算时长，尚未取得1–24个整数月的明确选择。")
    # Missing new intent is different from an unresolved attempt to change it.
    if old.get("status") == "needs_clarification" or previous.get("duration_conflict"):
        return {**_result("needs_clarification", "history", old.get("quote", ""), old.get("candidate_months", []),
                          old.get("reason", "此前的计算时长尚未选定。")), "awaiting_reply": old.get("awaiting_reply", False)}
    months = previous.get("months")
    if type(months) is int and 1 <= months <= 24:
        return _result("resolved", "history", old.get("quote", ""), [months], "同一任务没有新的时长要求，沿用已采用的月份。", months)
    return _result("missing", "none", "", [], "尚未取得用户明确选择的计算时长。", awaiting_reply=old.get("awaiting_reply", False))


def goal_months(plan, message, previous, *, previous_conflict=False, diagnostics=None):
    """Compatibility API for older callers; stateful code uses resolve_duration."""
    result = resolve_duration(plan, message, {"months": previous, "duration_conflict": previous_conflict}, diagnostics=diagnostics)
    return result["months"], result["status"] == "needs_clarification"


def clarification_question(resolution, language="zh-CN"):
    if language.startswith("en"):
        return "How many months should this calculation cover? Please choose a whole number from 1 to 24."
    prefix = "还没有提供计算时长。" if resolution.get("status") == "missing" else "本轮计算时长尚未确定，已暂停期间费用计算。"
    return prefix + "本次按几个月计算？请明确选择1–24个整数月。"
