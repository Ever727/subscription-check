"""Select bounded, verbatim evidence for a question after deep web research.

All fetched pages remain in the search record. This stage limits only the model
input, never treats a search snippet as evidence, and never joins quotations
across omitted text.
"""

from dataclasses import replace
import re
from urllib.parse import urlsplit

from web_scope import mismatch_reason, url_region


MAX_ANALYSIS_CHARS = 9000
MAX_PAGE_CHARS = 3000
MAX_ANALYSIS_PAGES = 4
TOPICS = {
    "price": r"价格|多少钱|费用|总价|pricing|price|cost|\$\s*\d|\d\s*(?:元|美元)",
    "renewal": r"续费|扣费|计费|renew|billing|recurring",
    "cancel": r"取消|退订|截止|cancel|terminat",
    "refund": r"退款|退费|refund|reimburs",
    "trial": r"试用|体验期|trial",
    "api": r"\bAPI\b|独立计费|单独计费|billed separately",
    "annual": r"年付|年费|年度|annual|yearly|per year|prepay",
    "commitment": r"最低期限|承诺期|违约|minimum term|commitment|early termination",
    "apple": r"App Store|Apple|苹果|iPhone|iPad",
    "family": r"家庭|成员|family|member|manager",
    "content": r"歌单|播放清[单單]|收藏|音乐库|音樂庫|保存|听歌|聽歌|下载|下載|广告|廣告|playlists?|saved music|library|collections?|downloads?|\bads\b|listen",
}
SPECIAL = (r"学生|student", r"企业|business|enterprise|席位|seat", r"有声书|audiobook", r"家庭|family")


def article_key(material):
    parsed = urlsplit(material.url)
    # Known article-id URL forms identify translations, not localized checkout
    # prices. Other sites only deduplicate identical text/URLs.
    match = re.search(r"/articles/(\d+)(?:-|/|$)", parsed.path)
    if match:
        return parsed.netloc, match[1]
    if parsed.netloc == "support.apple.com":
        match = re.search(r"/(\d{6})$", parsed.path)
        if match:
            return parsed.netloc, match[1]
    return material.url


def select_evidence(materials, question, focus="overview", links=(), *, scope=None,
                    max_pages=MAX_ANALYSIS_PAGES, max_chars=MAX_ANALYSIS_CHARS, prior=()):
    scope = scope or {}
    explicit = [key for key, pattern in TOPICS.items() if re.search(pattern, question, re.I)]
    defaults = {"cost": ["price", "renewal"], "renewal": ["renewal", "price"],
                "cancel": ["cancel", "renewal"], "refund": ["refund", "cancel"]}
    topics = list(dict.fromkeys(explicit + defaults.get(focus, ["price", "renewal", "cancel", "refund"])))
    patterns = [(re.compile(TOPICS[key], re.I), 3 if key in explicit else 1) for key in topics]
    chinese = bool(re.search(r"[\u3400-\u9fff]", question))

    def score(text):
        return sum(min(4, len(pattern.findall(text))) * weight for pattern, weight in patterns)

    def page_score(material):
        value = score(material.label) * 4 + score(material.content)
        for pattern in SPECIAL:
            if re.search(pattern, material.label, re.I) and not re.search(pattern, question, re.I):
                value -= 35
        if scope.get("region") and url_region(material.url) == scope["region"]:
            value += 50
        if material.url in links:
            value += 100
        # A small language preference breaks ties between article translations.
        value += 2 if bool(re.search(r"[\u3400-\u9fff]", material.label)) == chinese else 0
        return value

    selected, skipped = [], []
    seen = {article_key(item) for item in prior}
    texts = {"".join(item.content.split()) for item in prior}
    remaining = max_chars
    mismatches = 0
    for material in sorted(materials, key=page_score, reverse=True):
        reason = mismatch_reason(material.url, material.label, scope, material.content)
        if reason:
            skipped.append({"url": material.url, "reason": reason})
            mismatches += 1
            continue
        if (len(materials) > 1 and "/collections/" in material.url and material.url not in links):
            skipped.append({"url": material.url, "reason": "navigation_index"})
            continue
        if material.url not in links and any(re.search(pattern, material.label, re.I)
                and not re.search(pattern, question, re.I) for pattern in SPECIAL):
            skipped.append({"url": material.url, "reason": "different_audience"})
            continue
        key, normalized = article_key(material), "".join(material.content.split())
        if key in seen or normalized in texts:
            skipped.append({"url": material.url, "reason": "duplicate_article"})
            continue
        if len(selected) >= max_pages or remaining < 600:
            skipped.append({"url": material.url, "reason": "analysis_budget"})
            continue
        seen.add(key)
        texts.add(normalized)
        text = question_passages(material.content, patterns, min(MAX_PAGE_CHARS, remaining))
        selected.append(replace(material, content=text))
        remaining -= len(text)
    return selected, {"status": "pending", "retrieved_pages": len(materials),
                      "selected_pages": len(selected), "input_chars": max_chars - remaining,
                      "scope_mismatches": mismatches,
                      "sources": [{"url": m.url, "source_id": m.id, "chars": len(m.content)} for m in selected],
                      "omitted": skipped, "excerpted": any(len(m.content) != len(next(x.content for x in materials if x.id == m.id)) for m in selected)}


def question_passages(text, patterns, limit):
    if len(text) <= limit:
        return text
    # Keep complete nearby lines/sentences when possible, including a preceding
    # conditional or section heading. Rank windows rather than truncate the head.
    boundaries = [0] + [m.end() for m in re.finditer(r"\n|[。！？]|[.!?](?:\s|$)", text)] + [len(text)]
    candidates = []
    for pattern, weight in patterns:
        last = -1000
        for match in pattern.finditer(text):
            if match.start() - last < 350:
                continue
            last = match.start()
            start = max((b for b in boundaries if b <= max(0, match.start() - 300)), default=0)
            end = next((b for b in boundaries if b >= match.end() + 650), len(text))
            # An unbroken line can be enormous; retain its local context only.
            start, end = max(start, match.start() - 550), min(end, match.end() + 1000)
            value = weight * 8 + sum(min(3, len(p.findall(text[start:end]))) * w for p, w in patterns)
            candidates.append((value, start, end))
    # Always retain a small page heading, clearly separated from later excerpts.
    windows = [(0, min(250, len(text)))]
    used = windows[0][1]
    while candidates:
        covered = {index for index, (pattern, _) in enumerate(patterns)
                   if any(pattern.search(text[a:b]) for a, b in windows)}
        def rank(candidate):
            value, start, end = candidate
            missing = sum(weight for index, (pattern, weight) in enumerate(patterns)
                          if index not in covered and pattern.search(text[start:end]))
            return missing * 40 + value
        candidate = max(candidates, key=rank)
        candidates.remove(candidate)
        _, start, end = candidate
        extra = end - start - sum(max(0, min(end, b) - max(start, a)) for a, b in windows)
        if extra <= 0 or used + extra + 7 * len(windows) > limit:
            continue
        windows.append((start, end))
        windows.sort()
        merged = []
        for a, b in windows:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        windows = merged
        used = sum(b - a for a, b in windows)
    if len(windows) == 1 and used <= 250:
        return text[:limit]
    return "\n[…]\n".join(text[a:b] for a, b in windows)
