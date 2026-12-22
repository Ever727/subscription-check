"""Per-turn source ledger. Only the server assigns identities and locations."""
from datetime import datetime, timezone
from dataclasses import dataclass, replace
from decimal import Decimal
import json
import re

from calculator import calculate, decimal_value


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class EvidenceError(ValueError):
    """Only fixed codes and schema paths may be copied to diagnostics."""
    def __init__(self, code, message, path=""):
        super().__init__(message)
        self.code, self.path = code, path


def string(data, key, maximum=1000):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise EvidenceError("invalid_length", "请检查必填字段与长度。", key)
    return value.strip()


_DIGITS = {ch: n for n, ch in enumerate("零一二三四五六七八九")} | {"两": 2}
_NUMBER = re.compile(
    r"(?<![0-9.])(?:[0-9]{1,3}(?:[,，][0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
    r"|(?<![百千万亿零一二两三四五六七八九十])[零一二两三四五六七八九十]{1,3}"
    r"(?=\s*(?:个|席|人|月|元|期|年|队|套|份|团队|美元|人民币|港元))")
_CURRENCY = {
    "人民币": "CNY", "人民币元": "CNY", "RMB": "CNY", "美元": "USD", "美金": "USD", "US$": "USD",
    "港元": "HKD", "港币": "HKD", "HK$": "HKD", "欧元": "EUR", "€": "EUR", "英镑": "GBP",
    "£": "GBP", "日元": "JPY", "新台币": "TWD", "台币": "TWD", "新加坡元": "SGD",
    "新元": "SGD", "澳元": "AUD", "加元": "CAD", "元": "元", "$": "$", "¥": "¥", "￥": "¥",
}
_SYMBOL = "|".join(map(re.escape, sorted(_CURRENCY, key=len, reverse=True)))
_MARK = rf"(?:{_SYMBOL}|(?:CNY|USD|HKD|EUR|GBP|JPY|TWD|SGD|AUD|CAD|KRW|INR|CHF)(?![A-Za-z]))"
_PREFIX = re.compile(rf"({_MARK})\s*$", re.I)
_SUFFIX = re.compile(rf"\s*({_MARK})", re.I)
_MONTH = re.compile(r"\s*(?:个?月(?![份日])|months?\b)", re.I)
_YEAR = re.compile(r"\s*(?:年(?!份)|years?\b)", re.I)
_PERIOD = re.compile(r"\s*(?:期(?!限)|(?:billing\s+)?periods?\b)", re.I)
_COUNT = re.compile(r"\s*(?:个(?:新?团队)?|席(?:位)?|人|份|套|台|支|团队|队|(?:new\s+)?(?:teams?|seats?|users?)\b)", re.I)
_DOCUMENT = re.compile(
    r"\s*份\s*(?:规则|条款|材料|文件|原文|协议|文档|表述(?:一致|不同)|"
    r"(?:都|均|皆|分别)(?:未|没有|明确|已){0,2}(?:写明|规定|说明|列明|载明|提及|约定|注明))")
AMOUNT_SLOT = "{amount}"
_TOTAL = re.compile(r"(?:合计|小计|共计|共需|总计|总(?:费用|额|价|支出)|总共|共|total)\s*(?:为|是|约|需|支付|应付|[:：=])*\s*$", re.I)
_STAGE_COST = re.compile(r"(?:^|[，,。；;\n]|(?:前|后|持续|使用)\s*\d+\s*个?月)\s*(?:阶段)?费用\s*(?:为|是)\s*$")
_FIELD = (
    ("activation", r"开通费|开户费|初装费|激活费|开通费用"), ("first", r"首月|第一个月|第1个月"),
    ("monthly", r"月费|每月|月租|月价|月付"), ("annual", r"年费|年付|每年"),
    ("team", r"团队|teams?\b"), ("seat", r"席|seats?\b"),
)


def _field(text):
    # 首月需付月费 describes when the monthly fee is payable. A bare
    # 首月25元 or 首月优惠价25元 still identifies a distinct introductory price.
    text = re.sub(r"(?:首月|第一个月|第1个月)\s*(?:需|须|要|应)?(?:支付|付|缴纳|收取)\s*(?=月费|开通费|开户费|激活费|年费)",
                  "", text)
    return next((k for k, pattern in _FIELD if re.search(pattern, text, re.I)), "")


def _phrase(text, position):
    prefix = re.split(r"[,，；;。\n]", text[max(0, position-32):position])[-1]
    return re.sub(r"[\s:：]", "", prefix).casefold()


def _value(word):
    if word[0].isdigit():
        return Decimal(word.replace(",", "").replace("，", ""))
    tens, sep, units = word.partition("十")
    if sep and len(tens) <= 1 and len(units) <= 1 and units != "十":
        return Decimal(_DIGITS.get(tens, 1) * 10 + _DIGITS.get(units, 0))
    if word in _DIGITS:
        return Decimal(_DIGITS[word])


@dataclass(frozen=True)
class Figure:
    value: Decimal
    start: int
    end: int
    unit: str
    currency: str
    field: str
    total: bool = False
    restricted: bool = False


def figures(text):
    """Attach the adjacent unit to this occurrence, never to a whole quote."""
    previous = 0
    for match in _NUMBER.finditer(text):
        value = _value(match[0])
        if value is None:
            continue
        start, end = match.span()
        before = re.split(r"[,，。；;！!?\n]", text[max(previous, start-32):start])[-1]
        after = text[end:end + 24]
        previous = end
        # “哪一份” asks which item, not how many. Skip this token in place
        # so all other figures retain their original citation offsets.
        if match[0] == "一" and before.rstrip().endswith("哪") and after.lstrip().startswith("份"):
            continue
        left, right = _PREFIX.search(before), _SUFFIX.match(after)
        if right:
            previous += right.end()
        marks = {_CURRENCY.get(m[1].upper(), m[1].upper()) for m in (left, right) if m}
        if len(marks) > 1:
            marks.discard("元")
        currency = next(iter(marks)) if len(marks) == 1 else "mixed" if marks else ""
        field = ""
        if currency:
            unit = "money"
            if left:
                before = before[:left.start()]
            field = _field(before)
        elif _MONTH.match(after):
            unit = "months"
            # “前两个月每月…” bounds an initial rate. It can participate
            # in a calculation only alongside a separate user duration.
            if (before.strip() == "前"
                    and re.match(r"\s*个?月\s*[,，]?\s*(?:每月|月费)\s*(?:为|是)?\s*\d", after)):
                field = "initial_period"
        elif _YEAR.match(after) and value < 1000:
            unit = "years"
        elif _PERIOD.match(after):
            unit = "periods"
        elif (_DOCUMENT.match(after) or (re.search(r"(?:规则|条款|文件|协议)\s*$", before)
                                         and re.match(r"\s*份\s*一致", after))):
            unit = "documents"
        elif count := _COUNT.match(after):
            unit, field = "count", _field(count[0]) or _field(before)
        else:
            unit = ""
        restricted = unit in ("months", "periods", "years") and bool(re.search(
            r"优惠|试用|最低|最少|至少|起订|合约期|承诺期|(?:^|限)前\s*$", before)
            or re.match(r"\s*(?:个?月|年|期)(?:优惠|试用|起订|起付|起购|免费)", after))
        total = unit == "money" and bool(_TOTAL.search(before) or _STAGE_COST.search(text, max(0, start-64), start))
        yield Figure(value, start, end, unit, currency, field, total, restricted)


def render_amount(text, trace):
    """Fill one literal slot from a verified calculation before numeric and semantic review."""
    if AMOUNT_SLOT not in text:
        if "{amount" in text or (trace and ("{" in text or "}" in text)):
            raise EvidenceError("invalid_amount_slot", "请仅使用 {amount} 标注合计位置。")
        return text
    if not trace:
        raise EvidenceError("missing_calculation", "请绑定本轮复算编号。", "calculation")
    before, _, after = text.partition(AMOUNT_SLOT)
    if ("{" in before + after or "}" in before + after
            or re.search(r"[\d.＋+−—\-*/×÷=＝]\s*$", before)
            or re.match(r"\s*(?:[\d＋+−\-*/×÷=＝%％]|\.\d)", after)
            or _MONTH.match(after) or _COUNT.match(after)):
        raise EvidenceError("invalid_amount_slot", "每条结论只能使用一个独立的 {amount}。")
    if re.search(_MARK, before + " " + after, re.I):
        raise EvidenceError("currency_mismatch", "{amount} 已包含单位，请将单价另列。")
    rendered = before + trace["value"] + trace["display_unit"] + after
    if len(rendered) > 650:
        raise EvidenceError("invalid_length", "填入合计后答句超过650字。", "text")
    return rendered


def numbers(text):
    return {f.value for f in figures(text)}


class Ledger:
    def __init__(self, message, materials, history, mode):
        if mode == "switch":
            history = ()
        self.records, self.calculations = {}, {}
        self.version = 0
        self._indexed, self._blocked, self._image_changes, self._pending = {}, {}, [], []
        self._replaced_rates = {}
        self.mode = mode
        self.new_sources = []
        self.turn = len(history) + 1
        self.observed = max([0] + [n for n, t in enumerate([*history, {"mode": mode}], 1)
                                 if t.get("mode") == "after"])
        if message.strip():
            self.add("用户原话", "user", message, self.turn, mode=mode)
        for material in materials:
            self.material(material, self.turn)
        for n, item in enumerate(history, 1):
            if item.get("message"):
                self.add("历史用户原话", "user", item["message"], n, mode=item.get("mode", "normal"))
            for material in item.get("materials", []):
                self.material(material, n)
            for row in item.get("sources", []):
                self.add(row["label"], "web", row["content"], n, url=row["url"],
                         retrieved_at=row.get("retrieved_at"), truncated=row.get("truncated", False))
        # E identifiers are local to this ledger. Apply explicit user edits in
        # chronological order, independently of the current-first E ordering.
        for row in sorted(self.records.values(), key=lambda r: r["turn"]):
            if row.get("mode") == "correction":
                self._correct(row)

    def add(self, label, kind, content, turn, **fields):
        key = f"E{len(self.records) + 1}"
        if kind == "image" and turn < self.observed:
            fields["prior_observation"] = True
        self.version += 1
        fields.setdefault("truncated", False)
        self.records[key] = dict(id=key, label=label, kind=kind, content=content, turn=turn,
                                 historical=turn < self.turn, version=self.version, **fields)
        return key

    def material(self, row, turn):
        self.add(row["label"], row["kind"], row["content"], turn, page=row.get("page"),
                 truncated=bool(row.get("truncated")))

    def web(self, page):
        if not page.get("text"):
            return None
        row = dict(label=page["title"], kind="web", content=page["text"],
                   url=page["url"], truncated=bool(page.get("truncated")),
                   original_url=page.get("original_url", page["url"]),
                   retrieved_at=datetime.now(timezone.utc).isoformat())
        for old in self.records.values():
            if old.get("url") == row["url"] and old["content"] == row["content"]:
                return old["id"]
        self.new_sources.append(row)
        return self.add(turn=self.turn, **row)

    def _source(self, key):
        if not isinstance(key, str) or key not in self.records:
            raise EvidenceError("stale_reference", "请回读本轮证据目录。", "id")
        return self.records[key]

    def excerpt(self, key, offset=None, length=3200):
        row = self._source(key)
        excerpt = {k: v for k, v in row.items() if k != "content"}
        if row["kind"] == "image":
            if offset is not None:
                raise EvidenceError("wrong_material", "请按图片区域定位。", "id")
            return excerpt
        if offset is None:
            offset = 0
        if type(offset) is not int or not 0 <= offset <= len(row["content"]):
            raise EvidenceError("invalid_offset", "请提供原文范围内的字符位置。", "offset")
        text = row["content"][offset:offset + length]
        excerpt.update(text=text, offset=offset, more=offset + len(text) < len(row["content"]))
        return excerpt

    def payload(self, data, *, review=False):
        # Review does not inherit the main agent's transcript. Send independent
        # originals rather than extracts selected solely by the drafting model.
        docs, images, remaining = [], [], 42000 if review else 24000
        for key, row in self.records.items():
            limit = min(remaining, 10000 if review else 4000)
            item = self.excerpt(key, length=max(0, limit))
            remaining -= len(item.get("text", ""))
            docs.append(item)
            if row["kind"] == "image":
                images.extend([{"type": "text", "text": key + "（页面图片，时间以图中文字为准）"},
                               {"type": "image_url", "image_url": {"url": row["content"]}}])
        body = compact({**data, "documents": docs})
        return [{"type": "text", "text": body}, *images] if images else body

    def citation(self, ref):
        if not isinstance(ref, dict):
            raise EvidenceError("invalid_quote", "请使用证据编号和连续原文。")
        row = self._source(ref.get("id"))
        quote = string(ref, "quote", 600)
        cite = {k: v for k, v in row.items() if k != "content"}
        cite["quote"] = quote
        if row["kind"] == "image":
            if "offset" in ref:
                raise EvidenceError("invalid_offset", "图片仅支持区域定位。", "offset")
            cite["region"] = string(ref, "region", 100)
            cite["label"] += " · 图片识别摘录，待用户核对"
        else:
            if "region" in ref:
                raise EvidenceError("wrong_material", "只有图片需要提供区域。", "region")
            at = row["content"].find(quote)
            if at < 0:
                raise EvidenceError("invalid_quote", "请回读并逐字引用连续原文。", "quote")
            cite["offset"] = at
            cite["context"] = row["content"][max(at-240, 0):at + len(quote)+240]
        return cite

    def _positions(self, key):
        if key not in self._indexed:
            self._indexed[key] = list(figures(self.records[key]["content"]))
        return self._indexed[key]

    def _block(self, key, figure, code):
        # Retain the source for inspection. Invalidate exactly one occurrence,
        # never all fields with the same numeric value.
        self._blocked[key, figure.start] = code
        self.version += 1
        row = self.records[key]
        row["version"] = self.version
        row.setdefault("corrections", []).append({"offset": figure.start, "code": code})

    def _resolve_pending(self, target):
        # A later, explicit field selection resolves an earlier ambiguous edit.
        # Keep that edit's proposed value blocked; only the new edit is usable.
        for group in self._pending[:]:
            if target not in group:
                continue
            self._pending.remove(group)
            for source, offset in group:
                if self._blocked.get((source, offset)) != "ambiguous_correction":
                    continue
                del self._blocked[source, offset]
                row = self.records[source]
                row["corrections"] = [x for x in row["corrections"] if x["offset"] != offset]
                self.version += 1
                row["version"] = self.version

    def _correct(self, row):
        match = re.search(r"用户更正识别\n原值 (.+?)\n新值 (.+?)\n依据与来源 (.+)", row["content"], re.S)
        if not match:
            return
        key = row["id"]
        current = self._positions(key)
        old, new = ([f for f in current if match.start(i) <= f.start < match.end(i)] for i in (1, 2))
        # A complete old/new phrase can contain unchanged prices or quantities.
        for original in old:
            self._block(key, original, "superseded_input")
            if any((f.value, f.unit, f.currency, f.field) ==
                   (original.value, original.unit, original.currency, original.field) for f in new):
                continue
            replacement = new[0] if len(new) == 1 else None
            field = original.field or (replacement and replacement.field) or _field(match[3])
            unit = original.unit or (replacement and replacement.unit)
            self._image_changes.append((row["turn"], original.value, unit, field))
            matches = []
            for source, prior in self.records.items():
                if prior["turn"] >= row["turn"] or prior["kind"] == "image":
                    continue
                for f in self._positions(source):
                    if (f.value != original.value or (unit and unit != f.unit)
                            or (field and f.field and field != f.field)
                            or self._blocked.get((source, f.start)) == "superseded_input"):
                        continue
                    matches.append((source, f))
            # Prefer an exact printed field before trying known synonyms. This
            # also distinguishes fees that have no built-in label.
            phrase = _phrase(match[1], original.start - match.start(1))
            literal = [(s, f) for s, f in matches
                       if phrase and _phrase(self.records[s]["content"], f.start).endswith(phrase)]
            matches = literal or matches
            if field and any(f.field == field for _, f in matches):
                matches = [(s, f) for s, f in matches if f.field == field]
            named = [(s, f) for s, f in matches if self.records[s]["label"] in match[3]]
            matches = named or matches
            ambiguous = len(matches) > 1
            code = "ambiguous_correction" if ambiguous else "superseded_input"
            if len(matches) == 1:
                self._resolve_pending((matches[0][0], matches[0][1].start))
            elif ambiguous:
                self._pending.append({(s, f.start) for s, f in matches})
            for source, f in matches:
                self._block(source, f, code)
            if ambiguous:
                for f in new:
                    self._block(key, f, code)
            elif replacement and matches:
                target = matches[0][1]
                if target.unit == "money" and len(old) == 1:
                    self._replaced_rates[key, replacement.start] = target
                current[current.index(replacement)] = replace(
                    replacement, unit=replacement.unit or target.unit,
                    currency=replacement.currency or target.currency, field=field or target.field)

    def previous_rate(self, ref, figure):
        """Identify a superseded rate for note deduplication only, never for billing."""
        return self._replaced_rates.get((ref["id"], figure.start))

    def bindings(self, ref):
        """Return (source figure, exclusion reason) pairs for a verified citation."""
        if ref["kind"] == "image":
            for f in figures(ref["quote"]):
                obsolete = any(ref["turn"] < turn and value == f.value and (not unit or unit == f.unit)
                               and (not field or not f.field or field == f.field)
                               for turn, value, unit, field in self._image_changes)
                yield f, "superseded_input" if obsolete or ref.get("prior_observation") else None
        else:
            start = ref["offset"]
            for f in self._positions(ref["id"]):
                if start <= f.start and f.end <= start + len(ref["quote"]):
                    yield f, self._blocked.get((ref["id"], f.start))

    def current_input(self, ref, value, unit, currency, *, stage=False, selected_offset=None):
        """Bind an occurrence to its current value. Only a tariff stage may use an offer length."""
        candidates = [(f, reason) for f, reason in self.bindings(ref) if f.value == value]
        if not candidates:
            raise EvidenceError("amount_mismatch", "请逐字引用完整数字及其单位。", "inputs.*.quote")
        matching = [(f, reason) for f, reason in candidates if f.unit == unit]
        if not matching:
            if any(reason == "ambiguous_correction" for f, reason in candidates):
                raise EvidenceError("ambiguous_correction", "请指明更正针对的原项。", "inputs.*.quote")
            raise EvidenceError("unit_mismatch", "请核对数字所在短语的单位。", "inputs.*.unit")
        # A task with an explicitly selected location can distinguish two
        # identical quotes. A legacy first-match lookup still cannot.
        if (ref["kind"] != "image" and ref["offset"] != selected_offset
                and self.records[ref["id"]]["content"].find(ref["quote"], ref["offset"] + 1) >= 0):
            raise EvidenceError("ambiguous_input", "引文出现多次，请补充收费项和紧邻条件。", "inputs.*.quote")
        if len(matching) > 1 and len({(f.field, f.currency, reason) for f, reason in matching}) > 1:
            raise EvidenceError("ambiguous_input", "请缩短引文，定位到单一收费项。", "inputs.*.quote")
        f, reason = matching[0]
        if reason:
            raise EvidenceError(reason, "请核对更正针对的字段，并引用有效值。", "inputs.*.quote")
        if f.restricted and f.field != "initial_period" and not stage:
            raise EvidenceError("unit_mismatch", "优惠或最低期限不能代替用户的计算时长。", "inputs.*.quote")
        if unit == "money":
            # CNY is the legacy calculation code for a literal 元. Keep its
            # display unit, and do not elevate it to verified currency.
            if f.currency == "元" and currency == "CNY":
                if re.search(r"香港|台湾|日本|新加坡|澳大利亚|加拿大|澳门|美国|港币|港元|美元|日元|台币|HKD|USD",
                             ref.get("context", ref["quote"]), re.I):
                    raise EvidenceError("currency_mismatch", "请先核对原文中元所指的币种。", "currency")
            elif f.currency != currency:
                raise EvidenceError("currency_mismatch", "请核对原文币种，不可直接换币。", "currency")
        return f

    def compute(self, expression, currency, inputs):
        if not isinstance(inputs, dict) or not 1 <= len(inputs) <= 16:
            raise EvidenceError("missing_input", "请提供 1 至 16 个具名输入。", "inputs")
        if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
            raise EvidenceError("currency_mismatch", "请使用三位大写币种代码。", "currency")
        rows, refs, assumptions = {}, [], []
        verified = True
        for key, item in inputs.items():
            if (not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,29}", key) or
                    not isinstance(item, dict) or item.get("unit") not in ("money", "count", "months")):
                raise EvidenceError("invalid_input", "请核对具名输入的名称和单位。", "inputs.*")
            try:
                value = decimal_value(item.get("value"))
            except ValueError:
                raise EvidenceError("invalid_input", "请提供有界非负十进制字符串。", "inputs.*.value") from None
            unit = item["unit"]
            if "currency" in item and (unit != "money" or item["currency"] != currency):
                raise EvidenceError("currency_mismatch", "币种只用于同币种金额。", "inputs.*.currency")
            row = rows[key] = {k: item[k] for k in ("unit", "value", "id", "quote", "region", "assumption")
                               if k in item}
            if "assumption" in item:
                if unit == "money" or any(k in item for k in ("id", "quote", "region")):
                    raise EvidenceError("invalid_input", "仅非金额输入可单独使用假设。", "inputs.*.assumption")
                assumption = string(item, "assumption", 120)
                amounts = list(figures(assumption))
                if amounts and not any(f.value == value and f.unit in ("", unit) for f in amounts):
                    raise EvidenceError("invalid_input", "请核对假设中的数量和单位。", "inputs.*.assumption")
                assumptions.append(assumption)
            else:
                if not all(k in item for k in ("id", "quote")):
                    raise EvidenceError("missing_input", "输入需附证据编号和原文。", "inputs.*.quote")
                ref = self.citation(item)
                f = self.current_input(ref, value, unit, currency)
                row.update(turn=ref["turn"], version=ref["version"], field=f.field)
                if ref["kind"] != "image":
                    row["offset"] = f.start
                if unit == "money":
                    row["source_currency"] = f.currency
                    verified &= f.currency != "元"
                refs.append(ref)
        if any(row.get("field") == "initial_period" for row in rows.values()):
            if not any(row["unit"] == "months" and row.get("field") != "initial_period"
                       and row.get("turn") == self.turn and self.records[row["id"]]["kind"] == "user"
                       for row in rows.values()):
                raise EvidenceError("unit_mismatch", "首段费率期限须搭配用户另行明确的使用时长。", "inputs.*.quote")
        try:
            result, used = calculate(expression, rows)
        except (ValueError, ArithmeticError):
            raise EvidenceError("invalid_expression", "请核对表达式、变量、数值及单位。", "expression") from None
        if used != set(rows) or not any(item["unit"] == "money" for item in rows.values()):
            raise EvidenceError("invalid_expression", "必须使用全部输入，且至少包含一个金额。", "inputs")
        key = f"K{len(self.calculations) + 1}"
        trace = dict(id=key, expression=expression, inputs=rows, currency=currency,
                     currency_verified=verified, display_unit=currency if verified else "元",
                     value=format(result, "f"), assumptions=assumptions,
                     turn=self.turn, ledger_version=self.version)
        self.calculations[key] = (trace, refs)
        return trace

    def calculation(self, key):
        if not isinstance(key, str) or key not in self.calculations:
            raise EvidenceError("stale_reference", "请使用本轮已复算的编号。", "calculation")
        trace, refs = self.calculations[key]
        if trace["turn"] != self.turn or any(
                self._source(ref["id"])["version"] != ref["version"] for ref in refs):
            raise EvidenceError("superseded_input", "计算依据已变更，请重新复算。", "calculation")
        return trace, refs
