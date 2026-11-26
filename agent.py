"""Validate model evidence against subscription materials."""

import re
import unicodedata
from decimal import Decimal

from materials import FILE_TYPES, MAX_FILES, MAX_FILE_SIZE, MAX_MESSAGE_CHARS, MAX_TOTAL_SIZE
from model_api import CAUTIONS
from subscription import FIELDS, PRICE_QUALIFIER, EXTRA_COST, TIERED_PRICING, extract


PRICE_TOKEN = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,7})(?:\.[0-9]{1,2})?"
PRICE_EVIDENCE = re.compile(rf"(?:¥|人民币)\s*({PRICE_TOKEN})(?![0-9.,])|(?<![0-9.,+\-])({PRICE_TOKEN})\s*(?:人民币)?元")
PRICE_RANGE = re.compile(r"[0-9](?:\s*元)?\s*[-–—~至到]\s*(?:¥|人民币)?\s*[0-9]")
INTEGER = re.compile(r"0|[1-9][0-9]{0,8}")


def capabilities():
    return {
        "file_types": {suffix: {"kind": kind, "mime": media_type} for suffix, (kind, media_type) in FILE_TYPES.items()},
        "max_files": MAX_FILES,
        "max_file_bytes": MAX_FILE_SIZE,
        "max_total_bytes": MAX_TOTAL_SIZE,
        "max_message_chars": MAX_MESSAGE_CHARS,
    }


def evidence_for(entry, sources):
    if not isinstance(entry, dict) or not isinstance(entry.get("source_id"), str):
        return None
    material = sources.get(entry["source_id"])
    quote = entry.get("quote")
    if material is None or not isinstance(quote, str) or not 0 < len(quote.strip()) <= 500:
        return None
    quote = quote.strip()
    if material.kind in ("text", "web") and quote not in material.content:
        return None
    location = entry.get("location")
    return {
        "source": material.label,
        "source_id": material.id,
        "quote": quote,
        "location": location[:80].strip() if isinstance(location, str) and material.kind in ("image", "file") else "",
        "requires_review": True,
        "method": {"text": "模型提取", "image": "模型读图", "file": "模型读文档", "web": "公开网页摘录"}[material.kind],
        **({"turn": material.turn} if material.turn else {}),
        **({"url": material.url} if material.url else {}),
    }


def backed_amount(value, quote):
    if PRICE_QUALIFIER.search(quote) or PRICE_RANGE.search(quote) or re.search(r"仅(?:限)?新用户|仅(?:限)?新客|需.{0,8}优惠券", quote):
        return False
    for match in PRICE_EVIDENCE.finditer(quote):
        amount = Decimal((match[1] or match[2]).replace(",", ""))
        if value == int(amount * 100):
            return True
    return value == 0 and ("免费" in quote or "免收订阅费" in quote)


def read_model_value(field, raw, quote):
    if not isinstance(raw, str) or len(raw) > 9:
        return None
    if field in ("auto_renewal", "after_cancel"):
        if field == "auto_renewal" and re.search(r"已关闭|已取消|关闭成功|当前.{0,8}(?:关闭|开启)", quote):
            return None
        return {"true": True, "false": False}.get(raw)
    if field == "cycle":
        return raw if raw in ("按月", "按周", "按季", "按年", "其他") else None
    if not INTEGER.fullmatch(raw):
        return None
    value = int(raw)
    quote = unicodedata.normalize("NFKC", quote)
    if field in ("first_price", "renewal_price"):
        return value if backed_amount(value, quote) else None
    if field == "minimum":
        commitment = re.search(r"最低.{0,8}(?:期|月)|至少.{0,8}(?:订阅|付费|支付)|承诺|合约|连续支付", quote)
        if value == 0:
            return 0 if re.search(r"(?:无|不设|没有).{0,6}最低.{0,8}(?:期|月)|不要求.{0,8}(?:最低|连续付费)", quote) else None
        numbers = {int(count) for count in re.findall(r"([0-9]{1,3})\s*(?:个)?月", quote)}
        return value if value <= 999 and commitment and value in numbers else None
    if field == "cutoff":
        hours = {
            int(count) * (1 if unit in ("小时", "h") else 24)
            for count, unit in re.findall(r"([0-9]{1,3})\s*(小时|天|日|h\b)", quote)
        }
        return value if value in hours or (value == 0 and not hours) else None
    return None


def review_extraction(extracted, materials, *, corroborate=False, diagnostics=None):
    sources = {material.id: material for material in materials}
    findings = []
    cautions = []
    diagnostics = diagnostics if diagnostics is not None else []
    for entry in extracted["findings"]:
        evidence = evidence_for(entry, sources)
        if evidence is None:
            diagnostics.append({"stage": "rejected", "field": entry.get("field", "") if isinstance(entry, dict) else "", "reason": "来源或逐字引文无效"})
            continue
        field = entry.get("field")
        if not isinstance(field, str) or field not in FIELDS:
            continue
        value = read_model_value(field, entry.get("value"), evidence["quote"])
        if value is not None:
            if corroborate and sources[entry["source_id"]].kind == "text":
                matching = extract(field, [(evidence["source"], evidence["quote"])])
                evidence["requires_review"] = set(matching) != {value}
            findings.append((field, value, evidence))
        else:
            diagnostics.append({"stage": "rejected", "field": field, "reason": "值与支持范围或引文不符"})
    for entry in extracted["cautions"]:
        evidence = evidence_for(entry, sources)
        if evidence is None:
            continue
        kind = entry.get("kind")
        if isinstance(kind, str) and kind in CAUTIONS:
            quote = evidence["quote"]
            supported = {
                "conditional_price": bool(PRICE_QUALIFIER.search(quote) or PRICE_RANGE.search(quote) or re.search(r"新用户|新客|学生|资格|优惠券|满足.{0,12}条件", quote)),
                "tiered_pricing": bool(TIERED_PRICING.search(quote)),
                "extra_fee": bool(EXTRA_COST.search(quote) or re.search(r"违约金|手续费|补差价|额外.{0,8}费用", quote)),
                "different_plans": bool(re.search(r"不同(?:套餐|渠道|版本)|分别|套餐.{0,25}(?:或|另)|渠道.{0,25}(?:或|另)", quote)),
            }[kind]
            if supported:
                cautions.append({"kind": kind, "condition": quote, "applicability": "unresolved",
                                 "affects": ["cost", "obligation"] if kind == "extra_fee" else ["cost"],
                                 "message": CAUTIONS[kind], "evidence": evidence})
            else:
                diagnostics.append({"stage": "rejected", "field": kind, "reason": "风险引文没有具体限制条件"})
    proposed = {item.get("field") for item in extracted["findings"] if isinstance(item, dict) and isinstance(item.get("field"), str)}
    diagnostics.extend({"stage": "not_extracted", "field": field, "reason": "模型没有提取该字段"} for field in FIELDS if field not in proposed)
    return findings, cautions
