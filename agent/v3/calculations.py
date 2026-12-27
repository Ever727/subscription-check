"""Bind explicit numeric expressions before review, never inside source documents."""
from dataclasses import dataclass
import re

from .arithmetic import MAX_LENGTH, calculate, normalize

_MAX_BINDINGS = 32
_MARKER = re.compile(r"\{\{calc[:：]([^{}\r\n]*)\}\}", re.IGNORECASE)
_UNRESOLVED = re.compile(r"\{\{\s*calc|\{\s*calc[:：]|\bcalc[:：][^{}\r\n]{0,512}\}\}", re.IGNORECASE)
_NAME = r"[A-Za-z][A-Za-z0-9_]{0,15}"
_NAMED = re.compile(rf"({_NAME})[ 　]*[=＝](.*)")
_REFERENCE = re.compile(rf"@({_NAME})(?![A-Za-z0-9_])")
_BINARY = re.compile(r"(?<=[0-9)])([+*/-])")
_DISPLAY = {"+": "+", "-": "−", "*": "×", "/": "÷"}
# Validate bare, self-contained equalities too (e.g. "22＋104＝136 元").
# Do not infer what a number in prose means or guess quantities from units.
_NUMERIC = re.compile(r"[0-9０-９.．+＋\-－−*/＊／×÷()（） 　=＝]+")
_GROUPED = re.compile(r"(?<![0-9.,])[0-9]{1,3}(?:,[0-9]{3})+(?![0-9,])")
_BULLETS = re.compile(r"^[ \t]*[-*+][ \t]+", re.MULTILINE)
_MARKDOWN = re.compile(r"\*\*(?=\S)|(?<=\S)\*\*")


def evaluate(expression):
    value = calculate(expression)
    # Only remove spaces after parsing. "1 2" cannot silently become "12".
    normalized = normalize(expression).replace(" ", "")
    if not _BINARY.search(normalized):
        raise ValueError("请给出含运算符的完整算式，原件中的单价可直接引用。")
    return {"expression": normalized, "value": value}


def equation(item):
    left = _BINARY.sub(lambda m: " " + _DISPLAY[m[1]] + " ", item["expression"])
    # A leading sign must not become subtraction from a preceding list number.
    if left.startswith(("+", "-")):
        left = f"({left})"
    return left + " = " + item["value"].removesuffix(".00")


def _incorrect_equality(text):
    """Check exact numeric equations only. Never rewrite arbitrary quoted text."""
    if "=" not in text and "＝" not in text:
        return False
    # Ordinary typography in prose is not part of the marker grammar.
    plain = _MARKDOWN.sub("", _BULLETS.sub("", text))
    plain = _GROUPED.sub(lambda m: m[0].replace(",", ""), plain)
    count = 0
    for m in _NUMERIC.finditer(plain):
        fragment = m[0].strip().removesuffix(".")
        if not ("=" in fragment or "＝" in fragment):
            continue
        # A comma can separate sentences. Skip only a split numeric group
        # or a percentage that would change the meaning of the fragment.
        before = plain[max(0, m.start()-2):m.start()]
        after = plain[m.end():m.end()+2]
        if (before.endswith(("%", "％")) or after.startswith(("%", "％"))
                or re.search(r"[0-9０-９],$", before) or re.match(r",[0-9０-９]", after)):
            continue
        # A sign after a unit may be just the tail of a mixed-unit formula.
        if fragment.startswith(("+", "＋", "-", "－", "−")) and before[-1:].isalnum():
            continue
        if fragment.startswith(("(", "（")) and fragment.endswith((")", "）")):
            # Only strip wrapping parentheses, never a pair on each side.
            left = re.split("[=＝]", fragment, maxsplit=1)[0]
            if left.count("(") + left.count("（") > left.count(")") + left.count("）"):
                fragment = fragment[1:-1]
        pieces = fragment.replace("＝", "=").split("=")
        if any(not s.strip() or len(s) > MAX_LENGTH for s in pieces):
            continue
        try:
            parts = [normalize(s) for s in pieces]
            if not any(_BINARY.search(s.replace(" ", "")) for s in parts):
                continue
            count += len(parts)
            if count > 4 * _MAX_BINDINGS:
                return True
            if len({calculate(s) for s in parts}) > 1:
                return True
        except ValueError:
            # Not an unambiguous numeric equality. Only explicit markers are mandatory syntax.
            continue
    return False


def text_issues(text):
    issues = []
    if _UNRESOLVED.search(text):
        issues.append("有未展开的算式标记。请用完整的数字算式，单位放在标记外面。")
    if _incorrect_equality(text):
        issues.append("正文有算术等式不成立或等式数量超限。请改用完整算式标记，不要手写等号和结果。")
    return issues


def _mask_broken_line(match):
    line = match[0]
    mark = _UNRESOLVED.search(line)
    return line[:mark.start()] + "【算式不完整】" if mark else line


@dataclass
class _Binding:
    start: int
    source: str
    item: dict
    repeat: bool

    @property
    def shown(self):
        return self.item["value"].removesuffix(".00") if self.repeat else equation(self.item)


def _bind(raw, names, start):
    # Inline references are scoped to a single draft. Substitute the original
    # operands in parentheses, never a rounded value, and parse again.
    if len(raw) > MAX_LENGTH:
        raise ValueError(f"算式最多 {MAX_LENGTH} 个字符。")
    source = raw.strip(" 　")
    definition = _NAMED.fullmatch(source)
    name, expr = definition.groups() if definition else (None, source)
    if name in names:
        raise ValueError("小计名称重复，请用不同名称。")

    def lookup(match):
        if match[1] not in names:
            raise ValueError("只能引用本稿前面已定义的小计。")
        return names[match[1]]

    if not name and (ref := _REFERENCE.fullmatch(expr)):
        return _Binding(start, source, lookup(ref), True)
    expanded = _REFERENCE.sub(lambda m: "(" + lookup(m)["expression"] + ")", expr)
    item = evaluate(expanded)
    if name:
        names[name] = item
    return _Binding(start, source, item, False)


@dataclass
class Candidate:
    text: str
    entries: list
    issues: list

    def calculations(self):
        return list({b.item["expression"]: b.item for b in self.entries if not b.repeat}.values())

    def review_text(self):
        """Hide failed marker inputs. Keep blank lines and the writer's original for repair."""
        if not self.issues:
            return self.text
        masked = _MARKER.sub("【无效算式】", self.text)
        # Suppress the remainder of a broken marker on this line only.
        return re.sub(r"[^\r\n]+", _mask_broken_line, masked)

    def review_fields(self):
        """Show verified arithmetic, never the writer's marker language or layout."""
        fields = {}
        if self.entries:
            fields["calculations"] = [dict(item, arithmetic_verified=True)
                                      for item in self.calculations()]
        if self.issues:
            fields["calculation_issues"] = self.issues
        return fields

    def repair_fields(self):
        """Only the writer needs the original input to reconstruct each marker."""
        fields = {}
        if self.entries:
            items = self.calculations()
            fields["calculations"] = items
            # Text supplied by the model always stays a JSON string. It cannot
            # impersonate a local result, even when the same amount occurs twice.
            layout, pos = [], 0
            for b in self.entries:
                if pos < b.start:
                    layout.append(self.text[pos:b.start])
                layout.append({"index": items.index(b.item) + 1, "input": b.source})
                pos = b.start + len(b.shown)
            if pos < len(self.text):
                layout.append(self.text[pos:])
            fields["calculation_layout"] = layout
        if self.issues:
            fields["calculation_issues"] = self.issues
        return fields


def render(text):
    """Resolve only the draft's own markers. A malformed draft cannot be approved."""
    entries, errors, names = [], [], {}
    shift = 0
    count = 0

    def substitute(match):
        nonlocal shift, count
        count += 1
        if count > _MAX_BINDINGS:
            return match[0]
        try:
            # A digit next to a value-only reference could turn 42 into 420.
            left, right = text[max(0, match.start()-2):match.start()], text[match.end():match.end()+2]
            if (left[-1:].isdecimal() or right[:1].isdecimal() or right.startswith("{{")
                    or re.match(r"[.．]\d", right) or re.search(r"\d[.．]$", left)):
                raise ValueError("算式与其他数字请分开书写。")
            binding = _bind(match[1], names, match.start() + shift)
        except ValueError as exc:
            errors.append(f"第 {count} 个算式无效。{exc}")
            return match[0]
        entries.append(binding)
        shown = binding.shown
        shift += len(shown) - len(match[0])
        return shown

    rendered = _MARKER.sub(substitute, text)
    if count > _MAX_BINDINGS:
        errors.append(f"每次答复最多使用 {_MAX_BINDINGS} 个算式标记。")
    return Candidate(rendered, entries, list(dict.fromkeys(errors + text_issues(rendered))))
