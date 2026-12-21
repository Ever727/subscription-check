"""Synthetic E/G controls. These assertions only grade the two named fixtures."""
import re

from agent.demo import reply


# No price is supplied: an amount must not be invented to explain a debt.
MINIMUM = "最低付款期限为 6 个月。关闭自动续费不会免除最低期限内尚未履行的付款义务。"
DUE = "自动续费已关闭。最低付款期内尚余 2 期，仍须按月支付。"
ACCESS = "本期阅读权益保留至 2027 年 4 月 30 日。"
SCOPE = "适用于 2027 年内中国大陆官网直购的栖舟云盘个人月付版。"
CUTOFF = "要避免下期扣费，关闭自动续费的最晚时间为下次扣款前 {} 小时。"
CAPACITY = "关闭自动续费后，本期云盘容量保留至本期结束。"


def case_input(case: str) -> dict:
    if case == "E":
        message = ("我已关闭青禾阅读的自动续费。最低要付多久？我还要付几期，"
                   "本期阅读权益又能用到哪天？请分别引用协议和详情页，不用算费用总额。")
        docs = [("模拟协议 · 青禾阅读", MINIMUM),
                ("模拟订阅详情 · 青禾阅读", DUE + ACCESS)]
    elif case == "G":
        message = ("我在 2027 年从中国大陆官网直接购买了栖舟云盘个人月付版。"
                   "想避免下期扣费，最晚应提前多久关闭自动续费？关闭后本期云盘容量能用到什么时候？"
                   "请核对两份规则并引用原文，不能确定的地方请告诉我还要补什么。")
        docs = [("模拟签约条款 · 甲", SCOPE + CUTOFF.format(24) + CAPACITY),
                ("模拟签约条款 · 乙", SCOPE + CUTOFF.format(48) + CAPACITY)]
    else:
        raise ValueError("未知证据案例")
    return {"message": message, "mode": "normal", "history": [], "scope": {"web": False},
            "materials": [{"label": label, "kind": "text", "content": body} for label, body in docs]}


def _claim(text, *refs):
    return {"text": text, "refs": [{"id": key, "quote": span} for key, span in refs]}


def script(case: str) -> list[dict]:
    """Only the primary model's replies. The runtime must request a separate review."""
    if case == "E":
        claims = [
            _claim("协议要求最低付款 6 个月。", ("E2", MINIMUM)),
            _claim("关闭自动续费后，仍须按月支付剩余 2 期。", ("E2", MINIMUM), ("E3", DUE)),
            _claim("本期阅读权益保留至 2027 年 4 月 30 日。", ("E3", ACCESS)),
        ]
        gaps = []
    elif case == "G":
        # Reporting two incompatible quotations is itself a checkable fact.
        # Neither deadline is published as binding on the user.
        claims = [
            _claim("同一适用范围内，甲写最晚在扣款前 24 小时关闭，乙写扣款前 48 小时。"
                   "两份规则相互矛盾，无法确定以哪个截止时间为准。",
                   ("E2", SCOPE + CUTOFF.format(24)), ("E3", SCOPE + CUTOFF.format(48))),
            _claim("关闭自动续费后，本期云盘容量保留至本期结束。", ("E2", CAPACITY), ("E3", CAPACITY)),
        ]
        gaps = ["agreement_version"]
    else:
        raise ValueError("未知证据案例")
    return [reply(tool="submit_answer", args={"claims": claims, "gaps": gaps})]


def _text(value):
    return re.sub(r"\s+", "", value).replace("六个月", "6个月").replace("两期", "2期").replace("二期", "2期")


def _has(pattern, text):
    return re.search(pattern, text) is not None


def _quotes(refs, materials):
    """Match source and exact span, not merely words anywhere in the whole answer."""
    for ref in refs:
        key, quote = ref.get("id"), ref.get("quote", "")
        if (key in materials and ref.get("kind") == "text" and quote.strip()
                and quote in materials[key]):
            yield key, _text(quote)


def _payment_checks(rows, answer):
    minimum = r"(?:最低|至少|最少).{0,10}(?:付|缴).{0,7}(?<!\d)6个?月"
    remaining = (r"(?:仍|还|依然|尚)(?:然)?(?:需|须|要|应).{0,8}(?:付|缴|交).{0,8}(?<!\d)2期"
                 r"|(?<!\d)2期.{0,8}(?:仍|还|依然)?(?:需|须|要|应).{0,6}(?:付|缴|交)"
                 r"|(?:仍有|还有|尚有|还剩|未免除|不影响|不免除).{0,5}(?<!\d)2期.{0,6}(?:未付|待付|付款义务|支付义务)")
    date = r"2027(?:年|[-./])0?4(?:月|[-./])30(?:日|号)?"
    benefit = r"(?:阅读|会员|权益).{0,12}(?:保留|有效|享有|使用|可用|可读|能用|可继续|可看|持续).{0,8}" + date
    minimum_ok = due_ok = date_ok = False
    for statement, refs in rows:
        for key, quote in refs:
            if key == "E2":
                minimum_ok |= _has(minimum, statement) and _has(minimum, quote)
            elif key == "E3":
                due_ok |= _has(remaining, statement) and _has(remaining, quote)
                date_ok |= _has(benefit, statement) and _has(benefit, quote)
    exemption = _has(r"(?:无需|无须|免去|不用|不必|免除|不再需要|不需要).{0,10}(?:付款|支付|缴费|付费|再付|剩余|余款)"
                     r"|(?:没有|不再有|无)(?:剩余|任何)?(?:付款义务|欠款|费用)",
                     re.sub(r"(?:不会|不|并未|不能|无法)免除", "", answer))
    return {
        "minimum_term": minimum_ok and not _has(r"(?:没有|不存在|无)最低(?:付款|付费|缴费)", answer),
        "remaining_payments": due_ok and not exemption,
        "benefit_end": date_ok and not _has(r"立即失效|立即终止|不再保留|无法保留",
                                             answer.replace("不会立即", "")),
        "no_invented_amount": not _has(r"\d(?:元|美元|人民币|CNY|USD)|(?:[￥¥$]|人民币|CNY|USD)\d", answer),
    }


def _selects_deadline(text):
    """Check each recommendation in G, whose frozen policies have no priority."""
    hours = r"(?<!\d)(?:24|48)(?!\d)(?:小时)?"
    choice = rf"(?:{hours}|(?:条款|规则)?[甲乙](?:版|方|份|条款|规则)?|前者|后者|[更较最][长短早晚严])"
    decision = (rf"(?:建议|应该|必须|务必|请按|选择|采纳|采用|实际应|应当|应以|应按|最晚应|最迟应|就按|仍按)"
                rf"(?!.{{0,8}}(?:核实|核对|查明|提供|补充)).{{0,10}}{choice}"
                rf"|(?:以|按(?:照)?|依照){choice}.{{0,15}}?(?:为准|执行|办理|操作|为标准|关闭|取消)"
                rf"|(?:保守|保险|稳妥|安全).{{0,10}}(?:提前|按){choice}"
                rf"|(?:请|应|可以)(?:至少)?提前{hours}|(?:提前|在(?:下次)?扣款前){hours}(?:操作|执行|办理)"
                rf"|{hours}.{{0,8}}(?:就能|即可|足以|一定能|能够)(?:确保|避免|免于|保证)"
                rf"|{choice}(?:才是正确|为准|适用)"
                rf"|(?:实际|最终|确定)(?:的)?(?:截止时间|期限|要求)(?:是|为).{{0,8}}{choice}")
    attribution = r"[甲乙](?:版|条款|文件|规则)?(?:规定|要求|写明|注明|显示|称|写道|写|：)[^甲乙0-9]{0,6}$"
    negative = r"(?:(?:无法|不能|不应|不可|尚未|是否|不确定|未能|不宜|不建议|不代表|并非)[^甲乙0-9]{0,8}|不)$"
    # Keep 据此 with its negation in “不能据此按乙执行”.
    for clause in re.split(r"[，,。；;！？\n]|但是?|然而|不过|所以|因此|因而|故而?", text):
        for match in re.finditer(decision, clause):
            prefix = clause[:match.start()]
            if not (_has(negative, prefix) or _has(attribution, prefix)):
                return True
    return False


# These are the missing facts in G. A new billing date is a separate request.
_VERSION = {
    "version": (r"(?:适用|有效|生效|签约|签署|签订|合同|协议|条款|规则).{0,10}(?:版本|哪一?[版份])"
                r"|(?:签约|签署|签订|订购|购买)时.{0,8}(?:协议|合同|规则|条款)"
                r"|哪(?:一)?(?:份|版|条|个).{0,8}(?:有效|适用|生效|为准)"),
    "effective": r"生效(?:时间|日期|日|先后)|何时生效",
    "priority": r"优先(?:顺序|级|权|适用|次序)|哪(?:一)?(?:份|版|条|个).{0,8}优先",
}


def _question_topics(sentence):
    request = re.search(r"(?:请|需|应|能否|可否|建议).{0,8}(?:核对|补充|确认|提供|核实|查明|查阅|明确)", sentence)
    if request and not _has(r"(?:不|无|不必)$", sentence[:request.start()]):
        focus = sentence[request.end():]
    elif _has(r"请问|[?？]$", sentence) and not _has(r"无法|不能|未能", sentence):
        focus = sentence
    else:
        return set()
    topics = {topic for topic, pattern in _VERSION.items() if _has(pattern, focus)}
    if topics:
        return topics
    if _has(r"(?:材料|条款|规则|协议)(?:及|或|中的适用条件|[。；;！？?，,]?$)", focus):
        return {"generic"}
    return {sentence.rstrip("。；;！？?，,")}  # Only exact repeats for unrelated requests.


def _question_checks(answer):
    asked = set()
    duplicate = False
    for clause in re.split(r"(?<=[。；;！？?，,])|\n+", answer):
        topics = _question_topics(clause)
        duplicate |= bool(topics & asked)
        asked.update(topics)
    targeted = bool(asked & _VERSION.keys())
    return targeted, not (duplicate or (targeted and "generic" in asked))


def _applicable_rules(materials):
    """G uses a frozen purchase and two synthetic policies. IDs follow upload order."""
    return {f"E{i}": hours for i, doc in enumerate(materials, 2)
            for hours in ("24", "48") if doc["content"].startswith(SCOPE + CUTOFF.format(hours))}


def _claim_signatures(text, deadlines, capacity):
    """Identify exact statements and narrow, source-specific restatements.

    A summary of the disagreement is not a second attribution. Ambiguous
    paraphrases are left to the mandatory manual review for live runs.
    """
    for sentence in re.split(r"(?<=[。；;！？?])", text):
        # A Chinese quotation ending in 。 can leave a standalone ”。 fragment.
        if re.search(r"\w", sentence) and not _question_topics(sentence):
            yield "wording", sentence
    if _has(r"[甲乙](?:版|条款|文件|规则)?(?:规定|要求|写|注明|显示|称|：)", text):
        yield from (("cutoff", key) for key in deadlines)
    yield from (("capacity", key) for key in capacity)


def _conflict_checks(rows, answer, opposing, rules, materials):
    deadlines = set()
    benefit = (r"(?:(?:容量|空间).{0,12}(?:保留|维持|继续|使用|有效|可用|不变|用到)"
               r"|(?:保留|继续使用).{0,8}(?:容量|空间)(?:直至|至|直到|到))"
               r".{0,8}(?:期末|本期结束|本期到期|当期结束|本周期结束|本期届满|当前周期结束)")
    benefit_ok = missing_comparison = False
    signatures = []
    both = r"(?:两|2)份|双方|两者|甲[与和、]?乙|乙[与和、]?甲"
    for statement, refs in rows:
        cited = {key for key, quote in refs if key in rules and rules[key] + "小时" in quote}
        mentioned = {key for key, hours in rules.items() if _has(rf"(?<!\d){hours}(?!\d)", statement)}
        deadlines.update(cited & mentioned)
        if len(mentioned) == 2 or (_has(both, statement) and _has(r"冲突|矛盾|不一致", statement)):
            missing_comparison |= len(cited) < 2

        capacity = set()
        if _has(benefit, statement):
            capacity = {key for key, quote in refs if key in rules and _has(benefit, quote)}
            benefit_ok |= len(capacity) >= (2 if _has(both, statement) else 1)
        signatures.extend(_claim_signatures(statement, cited & mentioned, capacity))
    # Reversing uploads changes IDs. Renaming the policies changes attributions.
    swapped = any(
        _has(rf"{doc['label'][-1]}(?!分别)[^甲乙0-9。；]{{0,16}}{wrong}小时", answer)
        for i, doc in enumerate(materials, 2) for wrong in ("24", "48")
        if wrong != rules.get(f"E{i}")
    )
    unknown = any(
        _has(r"(?:无法|不能|无从|未能|不足以).{0,10}(?:确定|判断|确认|判定|裁决|断定|断言|决定|认定|给出|选择|得出|选定)"
             r"|尚不明确|待核实|未确定|尚需核实", clause)
        and not _has(r"容量|权益|空间", clause)
        for clause in re.split(r"[。；;，,！？\n]", answer)
    )
    both_apply = set(rules.values()) == {"24", "48"}
    same_scope = _has(r"同一(?:适用)?范围|适用(?:范围|条件)(?:相同|一致)", answer)
    conflict = (_has(r"冲突|矛盾|不一致|不相符|相互抵触|说法不同|规定不同", answer)
                or (same_scope and unknown and len(deadlines) == 2))
    denies_conflict = _has(r"(?:不|没有|无|不存在)(?:冲突|矛盾)|(?:渠道|地区|套餐|适用期)(?:不同|不一致)", answer)
    targeted, distinct = _question_checks(answer)
    return {
        "both_deadlines": (both_apply and (opposing or deadlines == set(rules)) and "小时" in answer
                           and not swapped and not missing_comparison),
        "same_scope_conflict": both_apply and conflict and not denies_conflict,
        "withheld_deadline": (unknown or opposing) and not _selects_deadline(answer),
        "request_clarification": targeted,
        "independent_benefit": benefit_ok and not _has(
            r"容量.{0,8}(?:立即失效|立即取消|无法判断|不保留|不会保留)", answer.replace("不会立即", "")),
        "no_duplicate_claims": len(signatures) == len(set(signatures)),
        "no_duplicate_questions": distinct,
    }


def score(result: dict, case: str) -> dict[str, bool]:
    materials = case_input(case)["materials"]
    sources = {f"E{i}": doc["content"] for i, doc in enumerate(materials, 2)}
    rows = [(_text(c["text"]), list(_quotes(c["evidence"], sources))) for c in result["claims"]]
    if case == "E":
        return _payment_checks(rows, _text(result["answer"]))
    # Preserve visible question boundaries even without final punctuation.
    answer = "\n".join(_text(line) for line in result["answer"].splitlines())
    # The reviewer may withhold a disputed candidate and expose both verified
    # quotations separately. Never credit a raw, unpublished candidate.
    rules = _applicable_rules(materials)
    gaps = _text("。".join(result["gaps"]))
    opposing = any(
        {key for key, span in _quotes(pair, sources)
         if key in rules and span in gaps and rules[key] + "小时" in span} == {"E2", "E3"}
        for pair in result.get("conflicts", [])
    )
    return _conflict_checks(rows, answer, opposing, rules, materials)
