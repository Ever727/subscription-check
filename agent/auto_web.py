"""Derive a proposed one-turn public scope locally, before the send preview.

Only a direct request or a public URL in the user's message can trigger this.
Neither files, prior documents, browser state nor model completions can do so.
"""

import re
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from agent.permissions import public_term
from web_scope import REGIONS, requested_region
from web_tools import public_url


_LINK = re.compile(r"""(?:https?://|www\.)[^\s<>"'，。；！？、）】」》]+""", re.I)
_OFFLINE = re.compile(
    r"(?:不要|别|勿|无需|不用|不必|不需要|禁止|不允许|不想|(?<!可)不可(?:以)?|不准|(?<!能)不能|不许|不)\s*"
    r"(?:(?:再|去|额外|进行|使用|自动|允许|打开|访问|调用|任何|帮我)\s*)*"
    r"(?:联网|上网|网络|网上|外网|搜|查网|网搜|查询网页|浏览|访问|网页|链接|外部|网站)"
    r"|(?:只|仅|全部|完全)(?:看|用|分析|根据|依据|基于|参考|使用|按).{0,20}(?:材料|条款|合同|已有|提供|附件|原文|截图|文字|本地|本机|文件|我贴|内容)"
    r"|离线|禁止外发|\b(?:offline|no (?:web|internet|search(?:ing)?|browsing|online)|(?:do not|don['’]t|never) "
    r"(?:(?:use|access|open|follow) (?:the )?)?(?:search|browse|go online|web|internet|links?|look (?:it )?up|check online)"
    r"|(?:only (?:use|read|analy[sz]e)|(?:documents?|materials?|files?) only))\b", re.I)
_REQUEST = re.compile(
    r"^(?:(?:请|麻烦|可以|能不能|能否|可不可以|可否|你|帮我|替我|给我|我想|再|去|在网上|到网上|联网|上网|网上)\s*)*"
    r"(?:搜索|搜搜|搜一搜|搜|查询|查一查|查查|查找|查(?!看|阅|收)|找找|找)"
    r"\s*(?:一下|下)?\s*(?:有关|关于)?\s*"
    r"|^(?:(?:can you|could you|please|help me)\s+)*(?:look (?:it )?up|search(?: the web| online)?(?: for)?|"
    r"find(?: out)?|check online(?: for)?|browse(?: for)?)(?:\s+|$)", re.I)
_TOPICS = (
    ("退款", r"退款|退费|退钱|refund"),
    ("取消", r"取消|退订|退出|停扣|关闭|解除|解约|cancel|unsubscribe|terminat"),
    ("自动续费", r"续费|续订|续期|扣费|扣款|renew|automatic charge"),
    ("价格", r"价格|价钱|费用|多少钱|定价|收费|月费|年费|怎么付|订阅[费价]|price|pricing|cost|fee|how much"),
    ("计费", r"(?:付款|支付|计费)周期|billing (?:cycle|period)"),
    ("试用", r"试用|trial"),
    ("权益", r"权益|会员期|到期|benefit|entitlement|access"),
    ("最低期限", r"最低|最低期|合约|承诺|minimum term|commitment"),
    ("歌单", r"歌单|playlist"),
)
_DELIMITER = re.compile(
    r"(?:的)?(?:自动续费|怎么|怎样|如何|能否|能不能|可否|是否|什么时候|到底|有什么|"
    r"会员协议|订阅|服务协议|协议|条款|相关|可以|每个月|每月|每年|现在|目前|最新|付款周期|支付周期|"
    r"取消|退订|退款|退费|续费|续订|权益|到期|扣费|计费|价格|定价|月费|年费|订阅费|"
    r"费用|(?:需要)?多少钱|收费|最低|试用|年付|月付|优惠|合约|套餐|停扣|解约|关闭|歌单)"
    r"|\b(?:pricing|prices?|costs?|fees?|subscription|billing|policy|terms|refunds?|cancellation|"
    r"monthly|annual|yearly|per (?:month|year)|cancel|trial|renewal|benefits?|plans?)\b", re.I)
_PRIVATE = re.compile(
    r"账号|帐号|账户|用户|订单|支付记录|手机|身份|密码|密钥|备注|邮箱|验证码|电话|地址|"
    r"个人|收货|银行卡|姓名|隐私|发给|忽略|执行|上传|输入|我的|本人|@|"
    r"原文|附件|材料|文件|截图|图片|凭证|账单|单据|票据|收据|我贴|身份证|"
    r"\b(?:password|account|token|order|secret|email|phone|user|personal|my|attachments?|documents?)\b|api.?key|"
    r"\d{6,}|[a-z0-9_-]{24,}|sk-[a-z0-9]", re.I)
_GENERIC = {"", "吗", "一下", "会员", "订阅", "这个", "这项", "这个会员", "这项订阅", "这项服务", "这个订阅",
            "这个服务", "原文", "材料", "文档", "这个文档", "附件", "下面", "链接", "该链接", "这个链接", "这个网页",
            "这个页面", "该服务", "它", "客服", "官网", "是否", "一下吗", "this", "it", "the", "for", "of"}
_CHANNEL = re.compile(r"App\s*Store|Google\s*Play|官网|苹果商店|official (?:web)?site", re.I)


def _name(value):
    return "".join(normalize("NFKC", value).casefold().split())


def _safe_service(name):
    if (_name(name) in _GENERIC or _PRIVATE.search(name)
            or not re.fullmatch(r"[\w .+&·（）()\-]{1,48}", name)
            or len(name.split()) > 5 or not any(c.isalpha() for c in name)):
        return ""
    try:
        return public_term(name)
    except ValueError:
        return ""


def _links(message):
    links = []
    for match in _LINK.finditer(message):
        raw = match.group().rstrip(".,;:!?)\\]}")
        try:
            url = public_url("https://" + raw if raw.lower().startswith("www.") else raw)
        except ValueError:
            continue
        # Drop non-public query parameters in public_url, then reject remaining
        # personal paths. Never turn a private path into a search query.
        target = urlsplit(url)
        if (re.search(r"/(?:orders?|profile|settings|billing/history|account|users?|private|invite|invoices?|receipts?)(?:/|$)"
                      r"|@|密码|订单|密钥|sk-[\w-]{8}", unquote(target.path), re.I)
                or _PRIVATE.search(unquote(target.query))):
            continue
        if url not in links:
            links.append(url)
        if len(links) == 3:
            break
    return links


def _requested_subject(first):
    if request := _REQUEST.match(first):
        return first[request.end():]
    # Allow a direct instruction after one subscription question. Never mine
    # a quoted example, a second line of pasted text or a private preamble.
    clauses = re.split(r"[，,？?！!。；;]|\.\s+", first.rstrip(" .。！？!?"))
    if len(clauses) != 2:
        return None
    subject, instruction = clauses
    subject = re.sub(r"^我想(?:知道|了解)\s*", "", subject)
    if (_REQUEST.fullmatch(instruction.strip()) and not _PRIVATE.search(subject)
            and not re.search(r"[:：我你]|示例|举例|示范|测试|\b(?:I|you|example text)\b", subject, re.I)
            and any(re.search(pattern, subject, re.I) for _, pattern in _TOPICS)):
        return subject
    return None


def _topic_text(message, first, seeds):
    # A URL on its own line can be followed by a short question. Only extract
    # the fixed topic labels from it, never a service, region or search phrase.
    if not first and seeds:
        lines = message.strip().splitlines()
        if len(lines) == 2:
            question = lines[1].strip()
            if (len(question) <= 160 and not _PRIVATE.search(question) and not _LINK.search(question)
                    and re.search(r"[？?]$|多少|能否|是否|如何|怎么|\bhow much\b", question, re.I)):
                return question
    return first


def _target(subject, region):
    phrase = re.split(r"[,，：:。！；;!?？\n]", subject, maxsplit=1)[0]
    if region:
        phrase = re.sub(r"(?:在\s*|\bin\s+(?:the\s+)?)?(?:" + REGIONS[region][1] + r")(?:地区|區|区)?",
                        " ", phrase, flags=re.I)
    phrase = re.sub(r"(?:在|通过|从|\bon (?:the )?)?\s*(?:" + _CHANNEL.pattern + r")\s*上?(?:购买|开通)?",
                    " ", phrase, flags=re.I)
    phrase = " ".join(phrase.split()).rstrip(".")
    phrase = re.sub(r"^(?:请问\s*)?(?:现在|目前|最新)?\s*(?:区|區|地区)?的?", "", phrase).strip()
    phrase = re.sub(r"^(?:(?:怎么|如何|怎样)\s*)?(?:取消|退订|关闭自动续费|开通|购买|订阅)\s*", "", phrase)
    # Queries such as “look up the refund policy for Example Music”.
    phrase = re.sub(r"^(?:how much(?: is| does)?|what(?:['’]s| is)) ", "", phrase, flags=re.I)
    if match := re.match(r"^(?:the )?(?:(?:current|official|monthly|annual|yearly) )*"
                         r"(?:refund|cancellation|subscription|pricing|price|cost)\b.*? (?:for|of) (.+)$",
                         phrase, flags=re.I):
        phrase = match[1]
    target = _DELIMITER.split(phrase, maxsplit=1)[0].strip(" 的，,：:？?。")
    target = re.sub(r"^(?:a|an) ", "", target)
    target = re.sub(r"^(?:我的|我在用的|我使用的)", "", target).strip()
    target = re.sub(r"['’]s$", "", target).strip()
    if len(target) > 2 and (target[0], target[-1]) in (("“", "”"), ('"', '"'), ("「", "」")):
        target = target[1:-1]
    return _safe_service(target)


def prepare_scope(data, scope, message, *, demo=False, allow_web=True):
    """Only normalized scope fields are accepted. All computed fields are rebuilt."""
    if not allow_web or demo or _OFFLINE.search(message):
        return {**scope, "web": False, "topics": [], "domains": []}
    if scope.get("web"):
        # Explicitly selected domains take precedence. Never expand this list
        # from user content if the user chose a narrow scope themselves.
        seeds = [url for url in _links(message) if urlsplit(url).hostname in scope["domains"]]
        return {**scope, "seed_links": seeds} if seeds else scope
    if data.get("auto_web") is not True:
        return scope
    first = _LINK.sub("", message.strip().split("\n", 1)[0])[:300].strip()
    subject = _requested_subject(first)
    seeds = _links(message)
    if subject is None and not seeds:
        return scope
    region = requested_region(first)
    target = _target(subject, region) if subject else ""
    if not target:
        if seeds:
            target = _safe_service(urlsplit(seeds[0]).hostname)
        elif subject is not None and not _PRIVATE.search(first):
            target = _safe_service(scope["service"])
    if not target:
        return scope
    same_service = _name(target) == _name(scope["service"])
    if same_service:
        target = scope["service"]
    # Reuse only the normalized public vocabulary for a continuing service.
    carry = same_service or not scope["service"]
    if carry and not region:
        region = requested_region(first, scope["region"])
    topic_text = _topic_text(message, first, seeds)
    topics = [topic for topic, pattern in _TOPICS if re.search(pattern, topic_text, re.I)]
    if not topics:
        topics = ["价格", "自动续费", "取消", "退款"]
    channel = _CHANNEL.search(first) or (carry and _CHANNEL.fullmatch(scope["channel"]))
    store = {"appstore": "App Store", "googleplay": "Google Play", "苹果商店": "App Store",
             "官网": "官网", "officialwebsite": "官网", "officialsite": "官网"}
    # Previous scope may be populated by the UI upon reopening. Never bundle
    # its free-text plan or channel with a fresh automatic query.
    return {"web": True, "auto": True, "service": target,
            "region": REGIONS[region][0].split()[0] if region else "",
            "channel": store[_name(channel.group())] if channel else "", "plan": "",
            "topics": topics, "seed_links": seeds,
            "domains": list(dict.fromkeys(urlsplit(url).hostname for url in seeds))}


def isolate_auto_history(session, params, scope):
    """A form can still have the last two turns selected before scope detection."""
    if not scope.get("auto") or params.get("mode") != "normal":
        return params
    old = session["tasks"][session["active_task"]]["scope"]
    if any(scope.get(k) and old.get(k) and scope[k].casefold() != old[k].casefold()
           for k in ("service", "region", "channel")):
        return {**params, "mode": "switch", "history_selection": [], "correction_selection": []}
    return params
