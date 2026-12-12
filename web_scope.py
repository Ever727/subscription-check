"""Trusted vocabulary for public searches and conservative scope checks."""

import re
from urllib.parse import parse_qsl, urlsplit

# A model may choose one topic and one previously read source. Never forward
# generated text, quoted website instructions, or account details as a query.
FOLLOW_UP_TOPICS = {
    "price": ("套餐价格", "各档套餐 定价 pricing plans monthly annual"),
    "renewal": ("续费规则", "自动续订 下次扣款 auto renew billing cycle"),
    "cancel": ("退订步骤和期限", "关闭自动续费 退订流程 how to cancel deadline"),
    "refund": ("退款条件", "退费申请 退款政策 request refund eligibility policy"),
    "terms": ("合约限制", "服务条款 提前解约 early termination minimum term"),
    "trial": ("试用到期规则", "免费试用 转付费 free trial automatic conversion"),
    "eligibility": ("适用资格", "适用资格 优惠限制 subscription eligibility restrictions"),
    "benefits": ("取消后的权益", "取消后 到期 权益保留 after cancellation access saved content"),
    "channel": ("购买渠道规则", "通过第三方订阅 billed through third party store"),
    "region": ("当地订阅条款", "当地定价 适用地区 local pricing subscription availability"),
}

# The first entry is the only label included in search keywords. Languages
# and currencies alone are not evidence of the user's billing region.
REGIONS = {
    "HK": ("香港 Hong Kong", r"香港|港区|港區|Hong\s*Kong|(?<![a-z])HK(?![a-z])"),
    "TW": ("台湾 Taiwan", r"[台臺][湾灣]|台区|台區|\bTaiwan\b|(?<![a-z])TW(?![a-z])"),
    "MO": ("澳门 Macau", r"澳[门門]|Maca[ou]"),
    "CN": ("中国大陆 Mainland China", r"中[国國]大[陆陸]|大[陆陸]地区|(?<![美英韩韓德法])[国國][区區]|Mainland China|\bCN\b"),
    "US": ("美国 United States", r"美[国國区區]|United States|\bUSA\b|(?<![a-z])(?-i:US)(?![a-z])|\bU\.S\.(?![a-z])"),
    "GB": ("英国 United Kingdom", r"英[国國区區]|United Kingdom|\bUK\b"),
    "JP": ("日本 Japan", r"日本|日区|日區|\bJapan\b|\bJP\b"),
    "SG": ("新加坡 Singapore", r"新加坡|新[国國]区|\bSingapore\b|\bSG\b"),
    "CA": ("加拿大 Canada", r"加拿大|加区|加區|\bCanada\b"),
    "AU": ("澳大利亚 Australia", r"澳大利[亚亞]|澳洲|澳区|澳區|\bAustralia\b"),
    "KR": ("韩国 South Korea", r"[韩韓][国國区區]|South Korea"),
    "IN": ("印度 India", r"印度(?!尼西)|\bIndia\b"),
    "DE": ("德国 Germany", r"德[国國区區]|\bGermany\b"),
    "FR": ("法国 France", r"法[国國区區]|\bFrance\b"),
    "TR": ("土耳其 Türkiye", r"土耳其|土区|土區|\bTurkey\b|\bTürkiye\b"),
}


def named_region(text):
    codes = [code for code, (_, pattern) in REGIONS.items() if re.search(pattern, text, re.I)]
    return codes[0] if len(codes) == 1 else ""


def requested_region(message, explicit=""):
    if explicit:
        return explicit.upper() if explicit.upper() in REGIONS else named_region(explicit)
    # Pasted links and their locale parameters describe the page, not the user.
    text = re.sub(r"(?:https?://|www\.)\S+", "", message, flags=re.I)
    return named_region(text.strip().split("\n", 1)[0][:300])


def url_region(url):
    parsed = urlsplit(url)
    for key, value in parse_qsl(parsed.query):
        if key.lower() in {"region", "locale", "lang"}:
            code = re.split("[-_]", value)[-1].upper()
            if code in REGIONS and (key.lower() == "region" or len(value) > 2):
                return code
    # Both zh-HK and hk-zh occur in practice. A single /fr/ or /de/ can be
    # just a language path and should not disqualify the article.
    segment = parsed.path.strip("/").split("/", 1)[0].upper()
    if re.fullmatch(r"[A-Z]{2}[-_][A-Z]{2}", segment):
        first, last = re.split("[-_]", segment)
        if last in REGIONS:
            return last
        if first in REGIONS:
            return first
    if segment in {"US", "HK", "TW", "CN", "JP", "GB", "SG", "AU", "CA", "KR"}:
        return segment
    if segment == "UK":
        return "GB"
    tld = (parsed.hostname or "").rsplit(".", 1)[-1].upper()
    return "GB" if tld == "UK" else tld if tld in REGIONS else ""


def mismatch_reason(url, title, scope, content=""):
    """Reject clear scope conflicts; an unknown region remains unknown.

    Use explicit restrictions near the start of an article, not keywords
    scattered through multi-product help text or lists of countries.
    """
    host = urlsplit(url).hostname
    channel = scope.get("channel")
    header = content[:350]
    exclusive = re.search(
        r"(?:仅适用[于於]|仅限|只适用于|only (?:applies to|available (?:in|for))|exclusively (?:in|for))"
        r"[^。？！\n.!?]{1,70}", header, re.I)
    limit = exclusive.group() if exclusive else ""
    if channel:
        apple = host == "apps.apple.com" or re.search(r"(?<![a-z])App Store(?![a-z])|苹果商店", title + " " + limit, re.I)
        play = host == "play.google.com" or re.search(r"(?<![a-z])Google Play(?![a-z])", title + " " + limit, re.I)
        if ((apple and not play and channel in ("官网", "安卓应用内", "Google Play"))
                or (play and not apple and channel in ("官网", "App Store"))):
            return "channel_mismatch"
    region = scope.get("region")
    if region:
        declared = named_region(limit) or named_region(title)
        detected = declared or url_region(url)
        if detected and detected != region:
            return "region_mismatch"
    return ""
