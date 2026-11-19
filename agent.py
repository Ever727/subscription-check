"""Validate model evidence and sign the state used in the local conversation."""

import base64
import hmac
import json
import re
import secrets
import time
import unicodedata
from decimal import Decimal

from materials import FILE_TYPES, MAX_FILES, MAX_FILE_SIZE, MAX_MESSAGE_CHARS, MAX_TOTAL_SIZE
from model_api import CAUTIONS, model_configured, model_name
from subscription import FIELDS, PRICE_QUALIFIER, extract


PRICE_TOKEN = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,7})(?:\.[0-9]{1,2})?"
PRICE_EVIDENCE = re.compile(rf"(?:¥|人民币)\s*({PRICE_TOKEN})(?![0-9.,])|(?<![0-9.,+\-])({PRICE_TOKEN})\s*(?:人民币)?元")
PRICE_RANGE = re.compile(r"[0-9](?:\s*元)?\s*[-–—~至到]\s*(?:¥|人民币)?\s*[0-9]")
INTEGER = re.compile(r"0|[1-9][0-9]{0,8}")
REVIEW_KEY = secrets.token_bytes(32)
REVIEW_SECONDS = 15 * 60


def capabilities():
    return {
        "model_configured": model_configured(),
        "model": model_name(),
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
    if PRICE_QUALIFIER.search(quote) or PRICE_RANGE.search(quote):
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
        return value if value <= 999 else None
    if field == "cutoff":
        hours = {
            int(count) * (1 if unit in ("小时", "h") else 24)
            for count, unit in re.findall(r"([0-9]{1,3})\s*(小时|天|日|h\b)", quote)
        }
        return value if value in hours or (value == 0 and not hours) else None
    return None


def review_extraction(extracted, materials, *, corroborate=False):
    sources = {material.id: material for material in materials}
    findings = []
    cautions = []
    for entry in extracted["findings"]:
        evidence = evidence_for(entry, sources)
        if evidence is None:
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
    for entry in extracted["cautions"]:
        evidence = evidence_for(entry, sources)
        if evidence is None:
            continue
        kind = entry.get("kind")
        if isinstance(kind, str) and kind in CAUTIONS:
            cautions.append({"message": CAUTIONS[kind], "evidence": evidence})
    return findings, cautions


def seal(purpose, value, seconds):
    payload = json.dumps({"value": value, "purpose": purpose, "expires": int(time.time()) + seconds}, separators=(",", ":")).encode()
    data = base64.urlsafe_b64encode(payload).decode("ascii")
    signature = hmac.digest(REVIEW_KEY, data.encode("ascii"), "sha256").hex()
    return f"{data}.{signature}"


def unseal(token, purpose, max_length):
    if not isinstance(token, str) or not token.isascii() or len(token) > max_length or token.count(".") != 1:
        return None
    payload, signature = token.split(".")
    expected = hmac.digest(REVIEW_KEY, payload.encode("ascii"), "sha256").hex()
    if not hmac.compare_digest(signature, expected):
        return None
    state = json.loads(base64.urlsafe_b64decode(payload))
    if state["purpose"] != purpose or state["expires"] <= time.time():
        return None
    return state["value"]


def sign_estimate(estimate):
    return seal("estimate", estimate, REVIEW_SECONDS)


def confirm_estimate(data):
    if data.get("confirmed") is not True:
        raise ValueError("请先对照原材料，确认模型提取的条款。")
    estimate = unseal(data.get("token"), "estimate", 8192)
    if estimate is None:
        raise ValueError("本次确认已失效，请重新核对材料。")
    return {"estimate": estimate}
