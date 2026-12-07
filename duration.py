"""Conservative checks for an explicit user-requested calculation duration."""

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
