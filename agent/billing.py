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
_OPENING = re.compile(r"首月|首年|首期|首次|第一[个]?[月年期]|开通|开设|新建|新团队|开办|新购|激活|开户")
_BOUNDED = re.compile(r"(?:起始阶段|优惠期|试用期|免费期?|前|接着|随后|后续|此后|之后)"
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


class _Plan:
    def __init__(self, ledger, args, plan_id):
        self.ledger = ledger
        self.id = plan_id
        self.goal = args["goal"]
        self.currency = args["currency"]
        self.refs = args["refs"]
        self.cites = {}
        self.items = []
        self.sources = set()
        self.gaps = list(args.get("gaps", []))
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
        self.covered = {cite["id"] for cite in self._evidence(self.scope) if self._covers(cite)}
        self.eligibility = {}

    def _covers(self, cite):
        if cite.get("truncated") or cite["kind"] == "user":
            return False
        match = _EXCLUSIVE.search(cite["quote"])
        if not match:
            return False
        sentence = self._context(cite, match.start())
        return not re.search(r"是否|有没有|有无|不保证|并非|无法确认|未确认|[?？]|吗", sentence)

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
            f = self.ledger.current_input(cite, value, unit, self.currency, stage=stage)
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
            _require(cite["kind"] == "user" and (not cite["historical"] or self.ledger.mode == "correction"),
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
        if _RESTRICT.search(restriction):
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
            event = charge.get("event", self.horizon)
            cite = self._ref(event, path + ".event")
            _require(self.goal != "remaining_due" and _OPENING.search(cite["quote"]),
                     "event_missing", path + ".event", "请引用本次开通事件或用户指定的首期情景。")
            price = self._price(charge["price"], charge, path + ".price")
            self._check_rate(price, noun, path + ".quantity", conditions=[*self.conditions, *charge.get("condition_refs", [])])
            self._line(charge, charge["price"], price, [*keys, event], units, noun, None, None)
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
        period = "开通时" if one_time else _period(start, end, _UNITS[self.unit])
        label = "开通费" if one_time else "年费" if charge["basis"] == "year" else "月费"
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
        if self.gaps or self.goal != "first_period":
            return
        for key in original | self.covered:
            if records[key]["kind"] == "image":
                continue
            doc = records[key]["content"]
            if (re.search(r"月费|每月|月租", doc)
                    and re.search(r"开通费\s*(?:为|是|[:：])?\s*[1-9]", doc)):
                _require("activation" in fields and bool(fields & {"monthly", "first"}),
                         "missing_charge", "charges", "请分别核对本次月费和原文另列的开通费。")

    def finish(self):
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
        return dict(id=self.id, version=self.ledger.version, turn=self.ledger.turn, items=self.items,
                    gaps=gaps, summary=summary)


def build_plan(ledger, args, plan_id):
    """Build from already schema-checked tool arguments without committing P/K records."""
    plan = _Plan(ledger, args, plan_id)
    for i, charge in enumerate(args["charges"]):
        plan.charge(charge, i)
    return plan.finish()
