"""Compile sourced tariff stages to review-only billing candidates.

A model supplies references and charging events.  It cannot supply amounts to
publish, formulae, line identifiers, a decision on completeness or approval.
"""
from decimal import Decimal
import re

from calculator import calculate, decimal_value
from .evidence import EvidenceError, figures


_UNITS = {"months": "个月", "years": "年", "periods": "期"}
_FIRST = re.compile(r"(?:首|第\s*[一1]\s*个?)([月年期])")
_FREE = re.compile(r"免费|免收(?:月费|年费)|零元试用")
_EXCLUSIVE = re.compile(r"(?:无|没有|不收取|不另收|不再收取)(?:任何)?(?:其他|其它|额外)(?:的)?(?:费用|收费|支出|款项)")
_OPENING = re.compile(r"(?:新?开通|开设|新建|开办|新购|激活|开户|首次(?:购买|办理|订阅|注册))"
                      r"(?!费|价|时|过|需|条款|规则|优惠|自动续|的?用户|的价格)")
_RENEWAL = re.compile(r"(?:续订|续费|续约|续期|续买)(?!价|时|规则|不收|免收|单价)")
_ACTIVATION_FEE = re.compile(r"开通费|开户费|初装费|激活费")
_ORDER_TYPE = re.compile(r"(?:本次订单|订单类型|办理类型|业务类型|交易类型)\s*[:：]\s*(首次开通|新开通|续订|续费)")
_UNCERTAIN = re.compile(r"是否|能否|还没|尚未|不确定|不清楚|不知道|分不清|没决定|要不要|还是|或者|可能|算不算")
_BY_REPORT = re.compile(r"原文|条款|协议|写着|显示|根据|规则|举例|例如|比如|朋友|同事|客服|别人|他人|"
                        r"了解|听说|咨询|想问|想知道|看看|好奇|打听|询问|比较|讨论|[“”「」『』\"‘’]|^>|说[:：]|提到")
_HYPOTHESIS = re.compile(r"假[设如]|如果|若|按.{1,80}(?:情景|假定|情况)")
_RESTORATION = re.compile(r"恢复(?:订阅|会员|套餐|开通)|重新开通|重新激活|再次开通")
_DIRECT = re.compile(r"^(?:我|本人|本次|这次|此次|这回|现在|仅|只|想|要|准备|假如|如果|若|假设|请问|请按|按|打算|计划|$)")
_NEGATED_OR_PAST = re.compile(r"不|没|未|非|无|别|已经(?!决定|确定|准备)|之前|上次|曾经|原来|以前|过去|去年|已$")
_UNPRICED_SETUP = re.compile(r"(?:另收|加收|需付|需支付|须缴)(?:取)?(?:一次性)?(?:开通|开户|激活)费|"
                             r"(?:开通|开户|激活)费(?:金额)?(?:待定|另计|见|以|未列|未写|未标)")
_BOUNDED = re.compile(r"(?:起始阶段|体验价|优惠价|优惠期|试用期|免费期?|前|接着|随后|后续|此后|之后)"
                      r"\s*(?:持续|为)?\s*[一二两三四五六七八九十\d]+\s*(?:个?月|年)")
_NEXT = re.compile(r"^(?:之后|后续|此后|随后|接着|次月起|到期后|期满后)")
_RESTRICT = re.compile(r"仅限|限新用户|仅(?:对|适用于)|限于")
_FIXED = '有期限的费率请引用条款时长，例如 {"price":"rate","duration_ref":"term"}。'
_ONGOING = '末段持续计费时省略 duration_ref，例如 {"price":"rate"}。'


def _clause(text, pos):
    """Use the actual surroundings, even if the agent quoted just one word."""
    return (re.split(r"[。；;！？\n]", text[max(0, pos-100):pos])[-1]
            + re.split(r"[。；;！\n]|(?<=[？?])", text[pos:pos+100])[0])


def _bounded_rate(before, after, field):
    """Look at the quoted rate and standalone durations immediately next to it.

    An adjacent clause may instead describe another fee or an entitlement.
    Its duration must not shorten a separately quoted, fixed monthly rate.
    """
    left = re.split(r"[，,]", before)
    right = re.split(r"[，,]", after)
    phrase = left[-1].strip()
    local = phrase + right[0]
    if field == "first" or _FIRST.search(phrase) or _BOUNDED.search(local):
        return True
    if field == "free" and any(f.unit in _UNITS for f in figures(local)):
        return True
    if len(left) > 1 and not _NEXT.search(phrase) and _BOUNDED.fullmatch(left[-2].strip()):
        return True
    return len(right) > 1 and bool(_BOUNDED.fullmatch(right[1].strip()))


def _require(ok, code, path, message):
    if not ok:
        raise EvidenceError(code, message, path)


def _checked(expression, inputs, expected):
    """Check actual contribution by operand, independently of its face value."""
    try:
        amount, used, factors = calculate(expression, inputs, with_factors=True)
    except (ValueError, ArithmeticError):
        raise EvidenceError("invalid_expression", "本次计费超出支持的数值范围。", "charges") from None
    _require(used == set(inputs) and expected == factors, "factor_mismatch", "charges",
             "各项目实际计费次数与期间或数量不符。")
    return format(amount, "f")


def _period(start, end, unit):
    if start + 1 == end:
        return f"第{end}{unit}"
    return f"第{start + 1}至第{end}{unit}"


def _unique(seq):
    return list(dict.fromkeys(seq))


def user_horizon(ledger, cite, selected_horizons=None):
    """An R2 history reference must match an explicitly approved occurrence."""
    if cite["kind"] != "user":
        return False
    if not cite["historical"]:
        return True
    if selected_horizons is None:
        return ledger.mode == "correction"
    return (cite["id"], cite["offset"], cite["quote"]) in selected_horizons


def _purchase_event(ledger, scenario):
    """Find an actual purchase request, never a matching word in the fee schedule.

    Inspect whole clauses, including negation before a selected quote. Only use
    same-task history if the latest user statement did not change the event.
    In particular, edits to the fee itself cannot create a new purchase.
    """
    users = (r for r in ledger.records.values() if r["kind"] == "user")
    for row in sorted(users, key=lambda r: r["turn"], reverse=True):
        request = row["content"].split("用户更正识别\n", 1)[0]
        request = re.split(r"(?:条款|页面原文|规则|套餐说明|材料)\s*[:：]", request, maxsplit=1)[0]
        events = {}
        for clause in re.split(r"[，,。；;！!？?\n]|而是|(?<=过)(?=现在|这次|本次)", request):
            clause = clause.strip()
            if not clause or len(clause) > 600 or _BY_REPORT.search(clause):
                continue
            for action, pattern in (("restore", _RESTORATION), ("opening", _OPENING), ("renewal", _RENEWAL)):
                match = pattern.search(clause)
                if not match:
                    continue
                if _UNCERTAIN.search(clause) or (_HYPOTHESIS.search(clause) and not scenario):
                    return "unknown", None
                prefix = clause[:match.start()]
                if _NEGATED_OR_PAST.search(prefix) or not _DIRECT.search(prefix):
                    continue
                if action == "renewal" and re.search(r"自动|以后|下次|到期|后续|关闭|取消", prefix):
                    continue
                if action in events and clause != events[action]["quote"]:
                    return "unknown", None
                events[action] = ledger.citation({"id": row["id"], "quote": clause})
                if action == "restore":
                    break  # 重新开通 must not match a new purchase.
        if events:
            return next(iter(events.items())) if len(events) == 1 else ("unknown", None)
        if (_OPENING.search(request) or _RESTORATION.search(request) or _RENEWAL.search(request)
                or re.search(r"开通过|老用户|老会员|已是会员", request)):
            # Do not revive a past opening after a changed or negated request.
            return "unknown", None
    return None, None


def _restoration_policy(ledger, cites):
    """Only an explicit rule for restoration can equate it with opening or renewal."""
    policies = {}
    for cite in cites:
        if cite["kind"] == "user" or cite["truncated"]:
            continue
        doc = cite["quote"] if cite["kind"] == "image" else ledger.records[cite["id"]]["content"]
        for sentence in re.split(r"[。；;！!\n]", doc):
            sentence = sentence.strip()
            if not _RESTORATION.match(sentence) or len(sentence) > 600 or _UNCERTAIN.search(sentence):
                continue
            suffix = _RESTORATION.sub("", sentence, count=1)
            if re.fullmatch(r"(?:时)?(?:按|视为|等同于)新开通(?:处理|收费|计费)?", suffix):
                outcome = "opening"
            elif re.fullmatch(r"(?:时)?(?:(?:按|视为)续订(?:处理|收费|计费)?|(?:免收|不收取?|无需支付)(?:一次性)?开通费)", suffix):
                outcome = "renewal"
            else:
                continue
            policies[outcome] = cite if cite["kind"] == "image" else ledger.citation(dict(id=cite["id"], quote=sentence))
    return next(iter(policies.items())) if len(policies) == 1 else ("unknown", None)


class _Plan:
    infer_policy = True
    once_period = "开通时"
    once_label = "开通费"

    def __init__(self, ledger, args, plan_id, *, selected_horizons=None):
        self.ledger = ledger
        self.selected_horizons = selected_horizons
        self.id = plan_id
        self.goal = args["goal"]
        self.currency = args["currency"]
        self.refs = args["refs"]
        self.cites = {}
        self.items = []
        self.sources = set()
        self.gaps = list(args.get("gaps", []))
        self.missing_ranges = []
        self.scope = args.get("coverage_refs", [])
        self.conditions = args.get("condition_refs", [])
        _require(1 <= len(self.refs) <= 16, "invalid_input", "refs", "请给出 1 至 16 项具名引文。")
        _require(re.fullmatch(r"[A-Z]{3}", self.currency), "currency_mismatch", "currency",
                 "请提供一个三字母币种代码。")
        for key, ref in self.refs.items():
            path = "refs." + key
            _require(re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,29}", key),
                     "invalid_input", "refs", "请用字母开头的短名称。")
            try:
                cite = ledger.citation(ref)
            except EvidenceError as exc:
                raise EvidenceError(exc.code, str(exc), path + "." + (exc.path or "quote")) from None
            _require(not cite.get("prior_observation"), "superseded_input", path,
                     "请核对本轮材料，不能使用过期的页面观察。")
            self.cites[key] = cite
        self.horizon = args["horizon"]
        self.length, self.unit = self._duration()
        self.base_keys = _unique([self.horizon, *self.conditions])
        self._evidence([*self.base_keys, *self.scope])
        self.scenario = self.goal == "scenario"
        self.eligibility = {}
        self.extra_evidence = []
        if self.infer_policy:
            self._infer_policy(args)

    def _infer_policy(self, args):
        ledger = self.ledger
        self.covered = {cite["id"] for cite in self._evidence(self.scope) if self._covers(cite)}
        self.event, self.event_ref = _purchase_event(ledger, self.scenario)
        for cite in self.cites.values():
            if cite["kind"] not in ("text", "image") or cite["historical"] or cite.get("truncated"):
                continue
            # Only a specific order, not promotional copy or a tariff, is
            # independent evidence for the account event. Preserve image labels.
            order = _ORDER_TYPE.fullmatch(self._context(cite).strip("。 "))
            if order and order[0] in cite["quote"]:
                action = "opening" if _OPENING.search(order[1]) else "renewal"
                if self.event is None:
                    self.event, self.event_ref = action, cite
                elif action != self.event:
                    self.event, self.event_ref = "unknown", None
        if self.event == "restore":
            sources = [*self.scope, *self.conditions]
            for charge in args["charges"]:
                sources.extend(charge.get("condition_refs", []))
                sources.extend(s["price"] for s in charge.get("stages", []))
                if "price" in charge:
                    sources.append(charge["price"])
            self.event, policy = _restoration_policy(ledger, self._evidence(sources))
            if policy:
                self.cites["$restoration"] = policy
                self.extra_evidence.append(policy)

    def _covers(self, cite):
        if cite.get("truncated") or cite["kind"] == "user":
            return False
        match = _EXCLUSIVE.search(cite["quote"])
        if not match:
            return False
        sentence = self._context(cite, match.start())
        return not re.search(r"是否|有没有|有无|不保证|并非|无法确认|未确认|[?？]|吗", sentence)

    def _coverage_candidates(self, rows):
        """Offer document IDs for another look. A match here never authorizes a total."""
        docs = {row["billing"]["price_ref"]["id"] for row in rows}
        for key in sorted(docs - self.covered):
            record = self.ledger.records[key]
            if record["kind"] not in ("text", "web") or record.get("truncated"):
                continue
            for match in _EXCLUSIVE.finditer(record["content"]):
                probe = dict(record, quote=match[0], offset=match.start())
                if self._covers(probe):
                    yield key
                    break

    def _context(self, cite, local_offset=0):
        if cite["kind"] == "image":
            return _clause(cite["quote"], local_offset)
        return _clause(self.ledger.records[cite["id"]]["content"], cite["offset"] + local_offset)

    def _ref(self, key, path):
        _require(key in self.cites, "missing_input", path, "此字段须指向 refs 中的一个引文。")
        return self.cites[key]

    def _evidence(self, keys):
        evidence = []
        for key in _unique(keys):
            citation = self._ref(key, "refs")
            if citation not in evidence:
                evidence.append(citation)
        return evidence

    def _number(self, key, unit, *, stage=False):
        path = "refs." + key
        cite = self._ref(key, path)
        raw = self.refs[key]
        _require(raw.get("unit", unit) == unit, "unit_mismatch", path + ".unit", "请核对该项数字的单位。")
        _require("currency" not in raw or unit == "money" and raw["currency"] == self.currency,
                 "currency_mismatch", path + ".currency", "不同币种须分别核算。")
        try:
            value = decimal_value(raw.get("value"))
        except ValueError:
            raise EvidenceError("invalid_input", "请填原文中的非负十进制数字字符串。", path + ".value") from None
        if unit != "money":
            _require(value > 0 and value == int(value), "invalid_input", path + ".value",
                     "整期和数量请使用正整数。")
        try:
            offset = raw.get("offset") if self.selected_horizons is not None else None
            f = self.ledger.current_input(cite, value, unit, self.currency, stage=stage, selected_offset=offset)
        except EvidenceError as exc:
            raise EvidenceError(exc.code, str(exc), path + "." + exc.path.split(".")[-1]) from None
        original = cite["quote"] if cite["kind"] == "image" else self.ledger.records[cite["id"]]["content"]
        _require(not re.search(r"[-−]\s*$", original[max(0, f.start-4):f.start]), "invalid_input",
                 path + ".quote", "不能将负数当作正数计费。")
        return value, f

    def _duration(self):
        cite = self._ref(self.horizon, "horizon")
        self.horizon_location = None
        text = cite["quote"]
        raw = self.refs[self.horizon]
        remaining = self.goal == "remaining_due"
        if remaining:
            _require(re.search(r"尚余|剩余|还剩|未付|待付|仍需|还要付|还需|尚有", text),
                     "duration_missing", "horizon", "请引用明确的剩余付款期数。")
        else:
            _require(user_horizon(self.ledger, cite, self.selected_horizons),
                     "duration_missing", "horizon", "请引用用户选定的计算期间。")
        first = _FIRST.search(text)
        if first and not remaining and (self.goal == "first_period" or "value" not in raw):
            self.horizon_location = (cite["id"], cite.get("region"), cite["offset"] + first.start())
            unit = {"月": "months", "年": "years", "期": "periods"}[first[1]]
            _require(raw.get("value", "1") == "1" and raw.get("unit", unit) == unit,
                     "unit_mismatch", "horizon", "首期只对应原文指定的一个计费周期。")
            return 1, unit
        unit = raw.get("unit")
        if unit is None and any(f.unit in _UNITS and not blocked for f, blocked in self.ledger.bindings(cite)):
            raise EvidenceError("missing_field", "原文已有期间数字，请填写对应的 value 和 unit。",
                                "refs." + self.horizon + ".unit")
        _require(unit in _UNITS and (unit != "periods" or remaining),
                 "duration_missing", "horizon", "请引用用户选定的整数月数、年数，或已确定的未付期数。")
        length, figure = self._number(self.horizon, unit)
        self.horizon_location = (cite["id"], cite.get("region"), figure.start)
        _require(not figure.restricted and figure.field != "initial_period"
                 and (self.goal != "first_period" or length == 1),
                 "duration_missing", "horizon", "请勿用促销期、最低期限或非首期时长代替请求的期间。")
        if remaining:
            # Read the clause around the exact occurrence, even if the quote
            # omitted a preceding “权益” or “已结清”.
            source = text if cite["kind"] == "image" else self.ledger.records[cite["id"]]["content"]
            before = re.split(r"[。；;！？\n]", source[max(0, figure.start-60):figure.start])[-1]
            after = re.split(r"[。；;！？\n，,]", source[figure.end:figure.end+40])[0]
            clause = re.split(r"[，,]", before)[-1] + after
            payment = re.search(r"未付|未缴|未还|待付|待缴|待还|欠款|应付|应缴|账单|缴费|扣费|支付|付款|还款|月供|需付|要付|需缴", clause)
            _require((unit == "periods" or payment)
                     and not re.search(r"权益|有效期|使用期|服务期|到期|试用期|免费期|会员期", clause)
                     and not re.search(r"已(?:全部)?(?:付清|结清|缴清)|无需(?:再)?(?:支付|付款|缴费)|无欠款", before + after),
                     "duration_missing", "horizon", "请引用实际未付的期数，权益剩余时间不能证明付款义务。")
        return int(length), unit

    def _price(self, key, charge, path):
        cite = self._ref(key, path)
        raw = self.refs[key]
        quote = cite["quote"]
        free = _FREE.search(quote) and raw.get("value", "0") == "0"
        if free and not any(f.unit == "money" for f, _ in self.ledger.bindings(cite)):
            _require(not re.search(r"不(?:再)?免费|非免费|未免费|除外|到期后|结束后", quote)
                     and raw.get("unit", "money") == "money" and raw.get("currency", self.currency) == self.currency,
                     "invalid_input", path, "请引用明确适用的免费阶段，无法确认资格时先核对。")
            field, offset, value = "free", cite.get("offset", 0) + _FREE.search(quote).start(), "0"
            currency = "元" if self.currency == "CNY" else self.currency
        else:
            amount, f = self._number(key, "money")
            _require(not f.total, "invalid_input", path, "请引用项目单价，不能把账单合计当成单价。")
            source = quote if cite["kind"] == "image" else self.ledger.records[cite["id"]]["content"]
            suffix = re.match(
                r"\s*(?:[\u4e00-\u9fff]{0,4}元|人民币|美金|港币|台币|[A-Za-z]{3})?\s*"
                r"(?:(?:[/／]|每)\s*个?(?:席位?|人|用户|团队)\s*)?"
                r"(?:[/／]|每)\s*个?(月|年|季度?|周|天|日|次|months?\b|years?\b)",
                source[f.end:f.end+40], re.I)
            if suffix:
                cycle = suffix[1].lower().removesuffix("s")
                expected = {"月": "month", "年": "year", "次": "once"}.get(cycle, cycle)
                actual = "once" if charge["kind"] == "once" else charge["basis"]
                _require(expected == actual, "unit_mismatch", path, "请按单价后面标明的计费周期核算。")
            field, offset, currency, value = f.field, f.start, f.currency, format(amount, "f")
        # Reattaching the identical tariff does not create a second billing event.
        original = self.ledger.records[cite["id"]]["content"]
        token = (original, offset) if cite["kind"] != "image" else (original, cite["region"], quote)
        _require(token not in self.sources, "duplicate_charge", path,
                 "同一价格出处已计入，请核对重复费目或阶段。")
        self.sources.add(token)
        if charge["kind"] == "once":
            _require(field not in ("monthly", "annual", "first"), "unit_mismatch", path,
                     "按期价格不能复用为一次性费用。")
        else:
            _require(field != "activation" and
                     not (field == "annual" and charge["basis"] == "month") and
                     not (field in ("monthly", "first") and charge["basis"] == "year"),
                     "unit_mismatch", path, "请核对收费项目与计费周期，不能直接折算。")
        return dict(id=cite["id"], quote=quote, value=value, unit="money", source_currency=currency,
                    field=field, offset=offset, version=cite["version"], turn=cite["turn"],
                    **({"region": cite["region"]} if "region" in cite else {}))

    def _length(self, key, path):
        _require(key in self.cites, "missing_input", path, "未找到该时长引文。" + _FIXED + _ONGOING)
        cite = self.cites[key]
        first = _FIRST.search(cite["quote"])
        unit = self.refs[key].get("unit")
        location = (cite["id"], cite.get("region"))
        hint = "horizon 只用于用户指定的总时长，不能代替费率期限。" + _FIXED + _ONGOING
        _require(key != self.horizon, "invalid_stage", path, hint)
        if first and "value" not in self.refs[key]:
            _require((*location, cite.get("offset", 0) + first.start()) != self.horizon_location,
                     "invalid_stage", path, hint)
            _require(first[1] == _UNITS[self.unit][-1] and unit in (self.unit, None),
                     "unit_mismatch", path, "请核对首段周期。" + _FIXED)
            return 1
        units = {f.unit for f, _ in self.ledger.bindings(cite)}
        _require(unit == self.unit and ("money" not in units or self.unit in units), "unit_mismatch", path,
                 f"duration_ref 请指向 {self.unit} 时长引文，不能引用单价。" + _FIXED + _ONGOING)
        length, figure = self._number(key, unit, stage=True)
        source = cite["quote"] if cite["kind"] == "image" else self.ledger.records[cite["id"]]["content"]
        before = re.split(r"[。；;，,！？\n]", source[max(0, figure.start-48):figure.start])[-1]
        after = re.split(r"[。；;，,！？\n]", source[figure.end:figure.end+20])[0]
        _require((*location, figure.start) != self.horizon_location, "invalid_stage", path, hint)
        _require(not re.search(r"最低|承诺期|起订|至少|最少|起购|合约期", before)
                 and not re.match(r"\s*(?:个?月|年|期)\s*(?:起订|起购|起付|最低|承诺期|合约期)", after),
                 "unit_mismatch", path, "最低期限不代表当前价格的适用时长。" + _FIXED)
        return int(length)

    def _quantity(self, key, path):
        if key is None:
            return 1, ""
        ref = self._ref(key, path)
        value, f = self._number(key, "count")
        noun = {"seat": "席", "team": "个团队"}.get(f.field, "人" if "人" in ref["quote"] else "份")
        return int(value), noun

    def _check_rate(self, price, noun, path, *, first=False, ongoing=False, conditions=()):
        original = (price["quote"] if "region" in price else self.ledger.records[price["id"]]["content"])
        pos = price["offset"]
        # Match the tariff attached to this price even if a short quote
        # omits the immediately preceding "per seat" or introductory clause.
        text = re.split(r"[。；;！？\n]", original[max(0, pos - 65):pos])[-1]
        suffix = re.split(r"[。；;！？\n]", original[pos:pos + 65])[0]
        phrase = re.split(r"[，,]", text)[-1].strip()
        if price["field"] == "free":
            _require(not re.search(r"不(?:再)?免费|未免费|非免费|免费(?:期)?(?:届满|结束)后", text + suffix),
                     "invalid_input", path, "此处没有可用的免费期依据。")
        restriction = _clause(original, pos)
        if self.infer_policy and _RESTRICT.search(restriction):
            criteria = re.search(r"(?:新用户|新客|学生|老用户|老客)", restriction)
            evidence = [r for r in self._evidence(conditions) if r["kind"] == "user"]
            if criteria:
                target = criteria[0]
                evidence = [r for r in evidence if target in r["quote"]
                            and not re.search(r"并?不(?:再)?是|并?非|不符合|能否|是否|[?？]|吗",
                                              self._context(r, r["quote"].find(target)))
                            and (self.scenario or not re.search(r"假[如设]|如果|若", r["quote"]))]
            _require(evidence,
                     "eligibility_missing", path, "请核实用户是否满足价格适用条件，或明确假设并引用依据。")
            if criteria:
                self.eligibility[price["id"], price["offset"]] = "按" + target + "条件"
        if re.search(r"每(?:个)?(?:席|人|用户)", phrase):
            _require(noun in ("席", "人"), "unit_mismatch", path, "请为每席价格提供席位数量。")
        if re.search(r"每(?:个)?新?团队", phrase):
            _require(noun == "个团队", "unit_mismatch", path, "请为每团队价格提供团队数量。")
        if self.goal != "remaining_due":
            _require(not (first and _NEXT.search(phrase)), "invalid_stage", path,
                     "后续价格不能直接作为首段价格。")
        if ongoing:
            _require(not _bounded_rate(text, suffix, price["field"]),
                     "invalid_stage", path + ".duration_ref", "不能延长有期限的费率。" + _FIXED)

    def _check_basis(self, charge, keys, path):
        basis = charge.get("basis")
        _require(basis in ("month", "year"), "missing_field", path + ".basis", "请明确月付或年付。")
        if self.unit == "periods":
            scope = [*keys, *self.scope, *(s["price"] for s in charge["stages"])]
            has_monthly = any(re.search(r"按月|每月|月费|月付|月租|[/／]\s*月", r["quote"])
                              for r in self._evidence(scope))
            _require(basis == "month" and has_monthly, "unit_mismatch", path + ".basis",
                     "请确认剩余每一期对应按月计费。")
        else:
            _require(self.unit == basis + "s", "unit_mismatch", path + ".basis", "原文计费周期与请求不符。")

    def charge(self, charge, index):
        path = f"charges[{index}]"
        keys = [*self.base_keys, *charge.get("condition_refs", [])]
        self._evidence(keys)
        qty = charge.get("quantity")
        units, noun = self._quantity(qty, path + ".quantity")
        if qty:
            keys.append(qty)
        if charge["kind"] == "once":
            _require("stages" not in charge and "price" in charge and "basis" not in charge,
                     "invalid_input", path, "一次性费用只需价格及适用事件，不要填写阶段和周期。")
            event = charge.get("event")
            cite = self._ref(event, path + ".event") if event else None
            _require(self.goal != "remaining_due", "event_missing", path + ".event",
                     "请按明确的未付期数核算，不能另加开户时的费用。")
            _require(not self.infer_policy or self.event != "renewal", "event_not_applicable", path + ".event",
                     "本次不适用首次开通费，请移除这一项并保留周期收费。")
            price = self._price(charge["price"], charge, path + ".price")
            if (self.infer_policy and self.event != "opening") or (not self.infer_policy and not cite):
                # Keep independently known recurring fees without silently
                # interpreting the missing opening event as a zero-price item.
                self.gaps.append("activation")
                return
            inferred = self.infer_policy and not (cite and cite["id"] == self.event_ref["id"]
                        and _OPENING.search(cite["quote"]) and cite["quote"] in self.event_ref["quote"]
                        and self.event_ref.get("offset", 0) <= cite.get("offset", 0))
            if inferred:
                # This private key cannot collide with a supplied ref name.
                event = "$purchase"
                self.cites[event] = self.event_ref
            if "$restoration" in self.cites:
                keys.append("$restoration")
            self._check_rate(price, noun, path + ".quantity",
                             conditions=[event, *self.conditions, *charge.get("condition_refs", [])])
            self._line(charge, charge["price"], price, [*keys, event], units, noun, None, None)
            if inferred:
                self.items[-1]["calculation"]["billing"]["event_inferred"] = True
            return
        stages = charge.get("stages")
        _require(charge["kind"] == "recurring" and stages and "price" not in charge and "event" not in charge,
                 "invalid_input", path, "请在周期收费项目中逐段填写价格和阶段长度。")
        self._check_basis(charge, keys, path)
        start = 0
        lengths = []
        for i, stage in enumerate(stages):
            location = f"{path}.stages[{i}]"
            field = location + ".duration_ref"
            _require("length" not in stage, "invalid_stage", field, "请删除旧字段 length。" + _FIXED + _ONGOING)
            length = stage.get("duration_ref")
            if length is None:
                _require(i == len(stages)-1, "invalid_stage", field,
                         "只有持续至期末的最后一段可以省略 duration_ref。" + _FIXED)
                stop = max(start, self.length)
            else:
                _require(length not in lengths, "invalid_stage", field,
                         "同一项的不同阶段各需独立的时长引文。" + _FIXED)
                lengths.append(length)
                stop = start + self._length(length, field)
            price = self._price(stage["price"], charge, location + ".price")
            stage_keys = [*keys, *lengths, *stage.get("condition_refs", [])]
            self._evidence(stage_keys)
            end = min(stop, self.length)
            if start < end:
                self._check_rate(price, noun, location, first=i == 0,
                                 ongoing=length is None and self.length - start > 1,
                                 conditions=[*self.conditions, *charge.get("condition_refs", []),
                                             *stage.get("condition_refs", [])])
                self._line(charge, stage["price"], price, stage_keys, units, noun, start, end)
            start = stop
        if start < self.length:
            self.gaps.append("price")
            interval = dict(start=start+1, end=self.length, unit=self.unit)
            if interval not in self.missing_ranges:
                self.missing_ranges.append(interval)

    def _record(self, text, evidence, expression, inputs, value, display, **details):
        line_id = f"{self.id}.K{len(self.items)+1}"
        details.update(plan_id=self.id, line_id=line_id, version=1)
        assumptions = [details["condition"]] if self.scenario else []
        trace = dict(id=line_id, expression=expression, inputs=inputs, value=value, display_unit=display,
                     currency=self.currency, currency_verified=display != "元", assumptions=assumptions,
                     turn=self.ledger.turn, ledger_version=self.ledger.version, billing=details)
        self.items.append(dict(text=text, evidence=evidence, calculation=trace))

    def _line(self, charge, key, price, keys, units, noun, start, end):
        one_time = start is None
        cycles = 1 if one_time else end-start
        display = price["source_currency"]
        period = self.once_period if one_time else _period(start, end, _UNITS[self.unit])
        label = self.once_label if one_time else "年费" if charge["basis"] == "year" else "月费"
        if price["field"] == "free":
            label = "免费期"
        proposed = charge.get("label", "")
        if (re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{1,16}", proposed)
                and proposed in price["quote"] and proposed.endswith(("费", "价", "租"))):
            label = proposed
        rate = price["value"] + display
        basis = "次" if one_time else "年" if charge["basis"] == "year" else "月"
        unit_price = rate + "/" + basis
        inputs = {"price": price}
        expression = "price"
        qty_text = f"{units}{noun}" if noun else ""
        if noun:
            qty_ref = self.cites[charge["quantity"]]
            inputs["units"] = dict(id=qty_ref["id"], turn=qty_ref["turn"], unit="count",
                                   value=str(units), quote=qty_ref["quote"])
            expression += " * units"
            unit_price += "/" + noun.lstrip("个")
        if not one_time:
            inputs["cycles"] = dict(id=self.id, turn=self.ledger.turn, unit=self.unit, value=str(cycles),
                                    derived_from=_unique(keys))
            expression += " * cycles"
        times = (f"{cycles}{_UNITS[self.unit]}" if not one_time else "1次")
        quantity = qty_text + " × " + times if noun else times
        factor = units * cycles
        value = _checked(expression, inputs, {"price": factor})
        sources = self._evidence([*keys, key])
        corrected = self.cites[key].get("mode") == "correction"
        condition = "按用户更正" if corrected else ""
        eligibility = self.eligibility.get((price["id"], price["offset"]))
        if eligibility:
            condition = "，".join(filter(None, [condition, eligibility]))
        if self.scenario:
            condition = "若按所述情景" + ("，" + condition if condition else "")
        prefix = (condition + "，") if condition else ""
        scope = "剩余" if self.goal == "remaining_due" else ""
        lead = "一次性" + label.removeprefix("一次性") if one_time else f"{scope}{period}的{label}"
        if factor == 1 and not noun:
            text = f"{prefix}{lead}为{value}{display}。"
        else:
            text = f"{prefix}{lead}按{unit_price}计，{quantity}合计{value}{display}。"
        derive = f"{rate} × {quantity} = {value}{display}"
        if not one_time:
            derive = f"{period}共 {end} − {start} = {cycles}{_UNITS[self.unit]}。{derive}"
        self._record(text, sources, expression, inputs, value, display, role="line", label=label,
                     period=period, quantity=quantity, unit_price=unit_price, condition=condition,
                     derivation=derive, start=None if one_time else start+1, end=end, cycles=cycles,
                     units=units, factors={key: factor}, depends_on=[], price_ref=price, price_key=key)

    def _check_coverage(self, rows):
        # Reject a dropped price even when another line has the same value.
        # A price explicitly placed outside the horizon was declared, just
        # not charged. Applicability and unseen terms still need model review.
        fields = {r["billing"]["price_ref"]["field"] for r in rows}
        price_docs = {r["billing"]["price_ref"]["id"] for r in rows}
        records = self.ledger.records
        original = {k for k in price_docs if records[k].get("mode") != "correction"}
        # An unrelated document saying "no other fees" cannot complete this quote.
        self.complete = bool(original) and original <= self.covered
        if self.goal == "remaining_due":
            return
        for key in sorted(original | self.covered):
            record = records[key]
            # Only quoted image regions are available as readable text.
            doc = (record["content"] if record["kind"] != "image" else
                   "\n".join(cite["quote"] for cite in self.cites.values() if cite["id"] == key))
            if not _ACTIVATION_FEE.search(doc):
                continue
            setup_rates = [f for f in figures(doc) if f.field == "activation" and f.unit == "money" and not f.total]
            activation = next((f for f in setup_rates if f.value > 0), None)
            if not activation and (setup_rates or not _UNPRICED_SETUP.search(doc)):
                continue
            if self.event == "renewal":
                self.extra_evidence.append(self.event_ref)
                if activation and record["kind"] != "image" and not record.get("corrections"):
                    clause = _clause(doc, activation.start)
                    if len(clause) <= 600:
                        self.extra_evidence.append(self.ledger.citation(dict(id=key, quote=clause)))
            elif self.event != "opening":
                self.gaps.append("activation")
            elif not activation and "activation" not in fields:
                self.gaps.append("price")
            elif not self.gaps:
                has_period = re.search(r"月费|每月|月租|年费|每年", doc)
                _require("activation" in fields and (not has_period or any(r["billing"]["start"] for r in rows)),
                         "missing_charge", "charges", "请分别核对本次周期费用和原文另列的开通费。")

    def finish(self):
        _require(self.items or "activation" not in self.gaps, "event_missing", "charges",
                 "无法确认是否新开通。请先计算其他已知项目，若无已知项目，请核对本次开通情况。")
        _require(self.items, "rate_missing", "charges", "请提供适用期间的价格。")
        rows = [item["calculation"] for item in self.items]
        self._check_coverage(rows)
        inputs, factors, refs = {}, {}, []
        expected = Decimal(0)
        for i, item in enumerate(self.items, 1):
            row = item["calculation"]
            inputs[f"line{i}"] = dict(unit="money", value=row["value"], id=row["id"], turn=row["turn"])
            facts = row["billing"]
            price_key = facts["price_key"]
            _require(price_key not in factors, "duplicate_charge", "charges", "请移除重复的收费项目。")
            factors.update(facts["factors"])
            expected += Decimal(facts["price_ref"]["value"]) * factors[price_key]
            refs.extend(r for r in item["evidence"] if r not in refs)
        refs.extend(r for r in self._evidence(self.scope) if r not in refs)
        refs.extend(r for r in self.extra_evidence if r not in refs)
        expression = " + ".join(inputs)
        value = _checked(expression, inputs, dict.fromkeys(inputs, 1))
        _require(Decimal(value) == expected, "factor_mismatch", "charges", "项目金额相加与计费次数不符。")
        display = "元" if any(r["display_unit"] == "元" for r in rows) else self.currency
        period = f"{self.length}{_UNITS[self.unit]}"
        if self.goal == "first_period":
            period = "首" + _UNITS[self.unit][-1]
        elif self.goal == "remaining_due":
            period = "剩余" + period
        else:
            period = "连续使用" + period
        partial = bool(self.gaps) or not self.complete
        label = "已知项目小计" if partial else "合计"
        condition = "、".join(_unique(r["billing"]["condition"] for r in rows if r["billing"]["condition"]))
        if self.scenario:
            condition = "若按所述情景，" + "、".join(
                f'{r["billing"]["label"]}计{r["billing"]["quantity"]}' for r in rows)
        prefix = condition + "，" if condition else ""
        if self.gaps:
            period = "仅计已列明细"
        text = f"{prefix}{period}{'，' if self.gaps else ''}{label}{value}{display}。"
        derivation = " + ".join(r["value"] for r in rows) + " = " + value + display
        self._record(text, refs, expression, inputs, value, display, role="subtotal" if partial else "total",
                     label=label, period=period, quantity="", unit_price="", condition=condition,
                     derivation=derivation, factors=factors, depends_on=[r["id"] for r in rows])
        gaps = _unique(self.gaps)
        summary = dict(plan_id=self.id, rows=[{"id": item["calculation"]["id"],
                            "role": item["calculation"]["billing"]["role"], "text": item["text"]}
                            for item in self.items], gaps=gaps,
                       next="请用 submit_answer 的 plan_id 引用此方案，不要重复提交金额。")
        extra = {"missing_ranges": self.missing_ranges} if self.missing_ranges else {}
        summary.update(extra)
        if not gaps and not self.complete and self.id == "P1":
            candidates = list(self._coverage_candidates(rows))
            if candidates:
                summary["check_coverage"] = candidates
        return dict(id=self.id, version=self.ledger.version, turn=self.ledger.turn, items=self.items,
                    gaps=gaps, summary=summary, **extra)


def build_plan(ledger, args, plan_id):
    """Build from already schema-checked tool arguments without committing P/K records."""
    plan = _Plan(ledger, args, plan_id)
    for i, charge in enumerate(args["charges"]):
        plan.charge(charge, i)
    return plan.finish()
