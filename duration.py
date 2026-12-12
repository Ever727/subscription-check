"""Model-led duration intent with provenance checks and legacy compatibility.

New plans decide intent semantically; this module checks their shape and quoted
source, not whether the user happened to use one of our old request patterns.
The 1–24-month regex grammar below is retained only for older plans that do not
carry ``duration_intent``.
"""

import re
import unicodedata


# Resource bound, not a supported-plan catalogue. Other units can use months=None
# and flow to the general calculation tool without inheriting an old duration.
MAX_CONTEXT_MONTHS = 1200
DIRECT_HEADING = re.compile(r"^(?:my (?:question|request)|user request|calculation request)\s*[:：]", re.I)
REFERENCE_HEADING = re.compile(
    r"^(?:(?:以下|这是|以下是)?(?:模拟)?材料(?:原文)?|(?:以下|这是|以下是)?(?:模拟)?(?:订阅)?条款"
    r"|(?:source|quoted|pasted|reference) (?:text|material)|materials?|terms|page text|quotation)"
    r"(?:如下|写着)?\s*[:：]", re.I
)
SINGLE_QUOTED = re.compile(r"‘[^’]*(?:’|$)")


# Legacy-only duration grammar. New model plans never use it for intent.
DIGITS = "零一二三四五六七八九"
MONTH_NUMBERS = {str(n): n for n in range(1, 25)}
MONTH_NUMBERS.update({DIGITS[n]: n for n in range(1, 10)})
MONTH_NUMBERS.update({"十" + (DIGITS[n - 10] if n > 10 else ""): n for n in range(10, 20)})
MONTH_NUMBERS.update({"二十" + (DIGITS[n - 20] if n > 20 else ""): n for n in range(20, 25)})
MONTH_NUMBERS["两"] = 2
COUNT = r"(?P<count>[0-9零一二两三四五六七八九十]+)\s*(?:个)?月"
REQUESTS = [
    re.compile(r"(?:请)?(?:帮我|给我)?\s*按\s*" + COUNT + r"(?:的)?(?:费用)?(?:示例)?(?:来)?(?:计算|测算|算)(?:一下)?(?:费用|总费用|总价|成本)?"),
    re.compile(r"(?:请)?(?:帮我|给我)?(?:计算|测算|算)(?:一下)?\s*" + COUNT + r"(?:的)?(?:费用|总费用|总价|成本)"),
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
MATERIAL_HEADING = re.compile(r"^(?:以下|这是)?(?:材料|(?:模拟)?(?:订阅)?条款|页面(?:文字|原文)?|原文|引用|转述)(?:如下|写着)?\s*[:：]")
REQUEST_HEADING = re.compile(r"^(?:我的请求|我的问题|用户请求|计算请求)\s*[:：]\s*")
# Accept an explicit cost scenario as well as a terse imperative. Keep the
# entire clause anchored: arbitrary conditions, alternatives and pasted prose
# must not become calculation requests just because they contain a month count.
COST_END = r"(?:(?:请)?(?:帮我|给我)?(?:从首期开始)?(?:一共|总共)?(?:计算|测算|算)(?:一下)?(?:总费用|费用|总价|成本)(?:是多少)?|(?:从首期开始)?(?:一共|总共)?多少钱|(?:总费用|总价|成本)(?:是多少|多少钱)|(?:请)?说明能否确定总价)"
COST_SUFFIX = re.compile(r"[,，、]?\s*" + COST_END + r"(?:[,，]?\s*并(?:解释|说明)(?:续费和取消条件|取消和续费条件))?[？?]?$")
SCENARIO = re.compile(r"(?:那|那么)?(?:如果)?(?:我)?只?(?:使用|用|订阅)\s*" + COUNT + r"[,，、]\s*" + COST_END + r"[？?]?")


def direct_request_quote(message, quote):
    """Check that at least one exact occurrence is outside marked material.

    This is a structural provenance boundary only. It does not decide whether
    the statement expresses a wish, a hypothetical scenario, or a duration;
    those interpretations belong to the model's duration_intent decision.
    """
    if not isinstance(quote, str) or not quote.strip() or not isinstance(message, str):
        return False
    quote = quote.strip()

    def mask(text):
        return re.sub(r"[^\r\n]", "\ufff0", text)

    # Mask in place rather than deleting, so separate passages cannot join into
    # an apparently continuous request. Newlines remain as source boundaries.
    text = QUOTED.sub(lambda match: mask(match[0]), message)
    text = SINGLE_QUOTED.sub(lambda match: mask(match[0]), text)
    visible, material_block = [], False
    for line in text.splitlines(keepends=True):
        heading = re.sub(r"^#{1,6}\s+", "", line.lstrip())
        if REQUEST_HEADING.match(heading) or DIRECT_HEADING.match(heading):
            material_block = False
        elif MATERIAL_HEADING.match(heading) or REFERENCE_HEADING.match(heading):
            material_block = True
        visible.append(mask(line) if material_block or heading.startswith(">") else line)
    return quote in "".join(visible)


def model_goal_months(plan, message, previous, previous_conflict, diagnostics):
    intent = plan.get("duration_intent")
    if intent == "inherit":
        return previous, previous_conflict
    if intent == "none":
        return None, False
    if intent == "unclear":
        diagnostics.append({"stage": "conflict", "field": "months", "reason": "模型判断本轮使用时长尚未明确，未沿用此前时长"})
        return None, True
    months = plan.get("months")
    if (intent == "explicit" and direct_request_quote(message, plan.get("duration_quote"))
            and (months is None or type(months) is int and 1 <= months <= MAX_CONTEXT_MONTHS)):
        diagnostics.append({"stage": "model_selected", "field": "months",
                            "reason": "已采用模型识别的使用时长；引用对应本轮用户请求" if months is not None
                            else "本轮请求使用其他时间单位，已清除此前月份并交由计算方案处理"})
        return months, False
    diagnostics.append({"stage": "rejected", "field": "months", "reason": "时长意图格式或用户请求引用无效，未沿用此前时长"})
    return None, True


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


def user_requests(message):
    # Keep boundaries; deleting quoted text could join unrelated pieces into an intent.
    text = QUOTED.sub(lambda m: "\n".join("\ufff0" for _ in m[0].split("\n")), message)
    material_block = False
    for line in text.splitlines():
        line = line.strip()
        if REQUEST_HEADING.match(line):
            material_block = False
            line = REQUEST_HEADING.sub("", line, count=1)
        elif MATERIAL_HEADING.match(line):
            material_block = True
        if material_block or line.startswith(">"):
            continue
        # Preserve question punctuation in its clause, so “计划用三个月吗？”
        # remains tentative. A following sentence like “不要联网” is separate.
        # Commas still cannot split away a condition or an alternative.
        for clause in re.split(r"(?<=[。；;！!？?])", line):
            clause = clause.strip().rstrip("。；;！!")
            months = requested_months(clause)
            if months is not None:
                yield months, clause


def goal_months(plan, message, previous, *, previous_conflict=False, diagnostics=None):
    diagnostics = diagnostics if diagnostics is not None else []
    if "duration_intent" in plan:
        return model_goal_months(plan, message, previous, previous_conflict, diagnostics)
    # Compatibility with saved extraction fixtures and older providers. New
    # structured plans always provide duration_intent and bypass this grammar.
    requests = list(user_requests(message))
    values = {months for months, _ in requests}
    months, quote = plan.get("months"), plan.get("duration_quote")
    valid_model = (type(months) is int and isinstance(quote, str) and bool(quote.strip())
                   and quote in message and requested_months(quote.strip().rstrip("。！!")) == months
                   and any(value == months and quote.strip().rstrip("。！!") in clause for value, clause in requests))
    if months is None and not quote:
        diagnostics.append({"stage": "not_extracted", "field": "months", "reason": "模型没有提取本轮请求的计算时长"})
    elif not valid_model:
        diagnostics.append({"stage": "rejected", "field": "months", "reason": "月份或引文未对应本轮明确的用户计算请求"})
    if len(values) > 1:
        diagnostics.append({"stage": "conflict", "field": "months", "reason": "本轮出现多个计算时长，需明确选用哪一个"})
        return None, True
    if values:
        selected = next(iter(values))
        if not valid_model:
            diagnostics.append({"stage": "recovered", "field": "months", "reason": "已从本轮明确的用户请求恢复计算时长"})
        return selected, False
    return previous, previous_conflict
