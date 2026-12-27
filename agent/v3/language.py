"""High-confidence language hints for the current question, never for retrieved content."""
import re


_HAN = re.compile(r"[\u3400-\u9fff]")
_EN = re.compile(r"\b(?:how|what|why|when|where|can|could|does|is|are|please|find|look up|search|check)\b", re.I)


def reply_language(request):
    # Use only the lead question. A pasted document, mixed languages and
    # translation instructions are better interpreted by the model.
    text = re.sub(r"(?:https?://|www\.)[^\s，。！？]+", " ", request[:1024], flags=re.I).strip()
    if not text:
        return ""
    lead = text.splitlines()[0][:350]
    if (re.search(r"翻译|原文摘录|双语|双語|translate|bilingual|quote verbatim|answer in both", text, re.I)
            or re.search(r"[\u3040-\u30ff\uac00-\ud7af]", lead)):
        return ""
    if re.search(r"(?:用|以)(?:英文|英语)(?:回答|答复|回复|说明)|\b(?:reply|respond|answer) in English\b", lead, re.I):
        return "en"
    if re.search(r"(?:用|以)(?:中文|汉语)(?:回答|答复|回复|说明)|\b(?:reply|respond|answer) in (?:simplified |traditional )?Chinese\b", lead, re.I):
        return "zh"
    if re.search(r"\b(?:reply|respond|answer|write) in |(?:用|以).{1,8}(?:语|文)|\b(?:Chinese|English)\b", text, re.I):
        return ""
    if not _HAN.search(lead) and _EN.search(lead) and len(re.findall(r"[A-Za-z]+", lead)) >= 3:
        return "en"
    if _HAN.search(lead) and re.search(r"请|帮我|多少|收费|如何|吗|能否|是否|怎么|查一下|[？]", lead):
        return "zh"
    return ""


def wrong_language(text, expected):
    """Only flag clear reversals. Currency, brand names and short replies are inconclusive."""
    if not expected:
        return False
    plain = re.sub(r"〔[^〕\n]*〕|https?://\S+", " ", text)
    han = len(_HAN.findall(plain))
    words = len(re.findall(r"[A-Za-z]{2,}", plain))
    return (expected == "en" and han >= 10 and han > 2 * words or
            expected == "zh" and not han and words >= 14)
