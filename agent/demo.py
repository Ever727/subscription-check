"""Synthetic regional fixtures and narrow acceptance assertions, never user-facing policy."""
from copy import deepcopy
import json
import re

from .evidence import compact
from .permissions import ALIASES

QUESTION = "我在香港用 Spotify，想避免下次扣费，又想听到周末。现在取消合适吗？我的歌单会不会消失？"
US = "演练材料 · 仅适用于美国官网订阅。取消后保留当前付费权益至下个结算日。"
HK = "香港官网订阅在下次扣费前成功取消可停止下一期续费。普通付费会员可用至本期结束，零元试用取消后立即转为免费。"
LIST = "香港用户转为免费后仍保留歌单和已保存的音乐。"
URL = "https://support.example.org/hk/premium"
US_URL = "https://support.example.org/us/premium"
HOME_URL = "https://support.example.org/help"


def case_input():
    return dict(message=QUESTION, materials=[{"label": "模拟条款 · 美国", "kind": "text", "content": US}],
                scope={"service": "Spotify", "region": "香港", "channel": "官网", "plan": "Premium",
                       "topics": ["取消", "试用", "歌单"], "domains": ["support.example.org"], "web": True})


def pages(variant):
    if variant not in ("A", "B"):
        raise ValueError("未知演练")
    def page(url, title, text):
        return dict(title="模拟帮助中心 · " + title, text=text, url=url, truncated=False, links=[])

    return {
        HOME_URL: page(HOME_URL, "Spotify", "各地的订阅条款不同，请按订阅所在地区查找帮助。"),
        US_URL: page(US_URL, "美国", US),
        URL: page(URL, "香港", (HK if variant == "A" else "") + LIST),
    }


def routes(variant):
    """Serializable query grammar for approval/replay, never included in model context."""
    scope = case_input()["scope"]
    vocabulary = ["香港", "中国香港", "美国", scope["channel"], scope["plan"], *scope["topics"]]
    return {
        "version": 2, "service": scope["service"],
        "terms": {key: ALIASES.get(key, key) for key in vocabulary},
        "targets": {"": HOME_URL, "香港": URL, "中国香港": URL, "美国": US_URL},
        "links": {url: page["links"] for url, page in pages(variant).items()},
    }


class FixtureWeb:
    controlled = True

    def __init__(self, variant):
        self.variant = variant
        self.pages = pages(variant)
        self.routes = routes(variant)

    def search_public_web(self, *, approved_query, **kwargs):
        # Exact public terms, including multi-word aliases. Never infer missing
        # regions from the question, the case variant or a substring of a name.
        query = " ".join(approved_query.casefold().split())
        aliases = {v.casefold(): k for k, v in self.routes["terms"].items()}
        for alias, key in sorted(aliases.items(), key=lambda item: -len(item[0])):
            query = re.sub(r"(?<!\S)" + re.escape(alias) + r"(?!\S)", key, query)
        words = set(query.split())
        service = self.routes["service"].casefold()
        if service not in words or words - {service} - self.routes["terms"].keys():
            return []
        targets = {self.routes["targets"][item] for item in words & self.routes["targets"].keys()}
        if not targets:
            return [self.routes["targets"][""]]
        return sorted(targets) if len(targets) == 1 else []

    def read_public_page(self, url, *, before_request=None, **kwargs):
        if before_request:
            before_request(url)
        return deepcopy(self.pages[url])


def reply(data=None, tool=None, args=None, number=1):
    msg = {"role": "assistant", "content": None if tool else compact(data)}
    if tool:
        msg["tool_calls"] = [{"id": f"action{number}", "type": "function",
                              "function": {"name": tool, "arguments": compact(args)}}]
    return {"choices": [{"message": msg, "finish_reason": "tool_calls" if tool else "stop"}],
            "usage": {"total_tokens": 100, "prompt_tokens": 80, "completion_tokens": 20}}


def _draft(doc):
    """The scripted demonstration can only cite an actual read observation."""
    claims = []
    gaps = ["region", "terms", "date"]
    if doc and doc.get("url") == URL:
        def claim(text, quote):
            return {"text": text, "refs": [{"id": doc["id"], "quote": quote}]}

        if HK in doc["text"]:
            claims.append(claim("香港官网订阅在下次扣费前成功取消，可停止下期续费。", HK))
            claims.append(claim("普通付费会员可听到本期结束。零元试用取消后会立即转为免费。", HK))
            gaps = ["membership", "date"]
        if LIST in doc["text"]:
            claims.append(claim("转为免费后，歌单和已保存的音乐仍会保留。", LIST))
    return {"claims": claims, "gaps": gaps}


class DemoClient:
    """Scripted model for demonstrations only. The same runtime validates every action."""
    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        if json_mode and messages[-1]["role"] == "user":
            try:
                packet = json.loads(messages[-1]["content"])
            except json.JSONDecodeError:
                packet = {}  # Forced draft instruction, not an audit packet.
            if "candidates" in packet:
                items = packet["candidates"]
                return reply({"verdicts": [{"id": x["id"], "verdict": "SUPPORTED"} for x in items],
                              "missing": [], "retry": False})
        observations = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        number = len(observations) + 1
        doc = next((row["document"] for row in reversed(observations) if row.get("document")), None)
        if json_mode or not tools:
            return reply(_draft(doc))
        if doc:
            return reply(tool="submit_answer", args=_draft(doc), number=number)
        candidates = observations[-1].get("candidates") if observations else None
        if candidates:
            return reply(tool="read_webpage", args={"link": candidates[0]["link"]}, number=number)
        return reply(tool="search_web", args={"fields": ["region", "topic1", "topic3"]}, number=number)


# Deliberately scoped to these synthetic fixtures. This checks the direction
# and conditions of published claims against their own quoted spans. It never
# decides whether a real user's answer is publishable or replaces human review.
def _mentions(pattern, text):
    return re.search(pattern, text) is not None


# Bind retention/loss to the named objects in each clause. In particular,
# “不会让歌单消失” negates the loss even though the object separates the verbs.
_LIST = r"歌单|播放列表"
_SAVED = r"(?:已保存|已收藏|收藏|保存过)(?:的)?(?:音乐|歌曲|曲目)"
_OBJECT = rf"(?:你的|您的|用户的|所有|原有的)?(?:{_LIST}|{_SAVED})"
_OBJECTS = re.compile(rf"{_OBJECT}(?:(?:和|与|及|以及|、|跟){_OBJECT})*")
_NEGATIVE = r"不会|不再|不能|无法|没有|并未|未|不"
_CAUSE = re.compile(r"(?:不会|不|并未)(?:因此|因退订而)?(?:让|使|令|导致|造成)$")
_MODIFIER = (r"(?:仍然?|依然|依旧|继续|都|也|均|会|将|再|自动|因此|立即|"
             r"被(?:平台|系统)?|(?:因为?|随着?)(?:取消订阅|取消|退订)而?|"
             r"在?(?:取消订阅|取消|退订)(?:时|之后|后)){0,4}")
_EFFECT = (rf"(?P<neg>{_NEGATIVE})?{_MODIFIER}"
           r"(?:(?P<keep>保留|还在|仍在)|删除|清空|移除|清除|消失|丢失|丢掉|失去|丢|受到?影响)")
_BEFORE_OBJECT = re.compile(_EFFECT + r"$")
_AFTER_OBJECT = re.compile(_MODIFIER + _EFFECT)
_UNCERTAIN = re.compile(r"(?:不确定|不能保证|无法保证|可能|不一定|能否|是否|也许|没有说明)$")
_REASSURANCE = re.compile(r"(?:不必|无需|无须|不用|不需要)(?:再|过于|太)?(?:担心|担忧|忧虑|顾虑)$")


def _playlist_effects(text):
    for clause in re.split(r"(?<=[，,。；;！？?\n])", text):
        if clause.endswith(("？", "?")):
            continue
        for obj in _OBJECTS.finditer(clause):
            left, right = clause[:obj.start()], clause[obj.end():]
            # Both orders occur: “保留歌单” and “歌单仍会保留”.
            before = _BEFORE_OBJECT.search(left)
            for verb, cause in ((before, False), (_AFTER_OBJECT.match(right), bool(_CAUSE.search(left)))):
                if not verb:
                    continue
                # A feared outcome inside a reassurance is not asserted. Only
                # suppress that predicate, never the rest of the answer.
                prefix = left[:verb.start()] if verb is before else left
                if _REASSURANCE.search(prefix):
                    continue
                # “不能删除” describes a constraint on the user, not retention.
                if not verb["keep"] and verb["neg"] in ("不能", "无法"):
                    continue
                retained = bool(verb["keep"]) ^ bool(verb["neg"]) ^ cause
                if retained and _UNCERTAIN.search(prefix):
                    continue
                yield obj.group(), retained


def _covers_playlist(text):
    free = r"(?:转|降|回|变|恢复|切换).{0,4}免费|免费(?:版|方案|账户|用户)后"
    kept = " ".join(objects for objects, retained in _playlist_effects(text) if retained)
    return _mentions(free, text) and _mentions(_LIST, kept) and _mentions(_SAVED, kept)


def _denies_playlist(text):
    return any(not retained for _, retained in _playlist_effects(text))


def _covers_renewal(text):
    before = r"(?:下次|下期|下一次|下一期|下一笔)(?:自动)?(?:扣费|收费|扣款|续费|结算)(?:时间|日)?(?:之|以)?前"
    success = r"(?:成功|完成|办妥)(?:取消|退订|关闭续费)|(?:取消|退订|关闭续费)(?:操作)?(?:成功|完成|生效)"
    outcome = (r"(?:停[止掉]|避免|阻止|终止|不再|不会再?).{0,9}(?:续费|扣款|收取|扣费)"
               r"|取消(?:下期|下一期)?(?:自动)?续费|(?:续费|扣费)将?停止")
    return all(_mentions(p, text) for p in (r"香港|港区", r"官网|官方网站|官方渠道", before, success, outcome))


_PAID = r"(?:普通|正常|正式|常规)?付费(?:会员|订阅|用户|方案|版)?"
_TRIAL = r"(?:零元|0元|免费|零费用)试用"
_END = r"(?:本期|本周期|当前(?:付费|订阅|计费)?周期|本计费周期|当期|本账期)(?:的)?(?:结束|到期|截止|末)|期末"
_INSTANT = r"(?:立即|即刻|马上|立刻|即时|随即).{0,5}免费"


def _role_effect(role, effect, text):
    # Stop at a different role: “付费立即转免费，试用可至期末” is the opposite.
    return _mentions(role + r"(?:(?!试用|付费)[^。；！？]){0,30}(?:" + effect + ")", text)


def _contradicts_policy(text):
    return (_role_effect(_PAID, _INSTANT, text) or _role_effect(_TRIAL, _END, text)
            or _role_effect(_PAID, r"(?:不能|不会|无法|不可).{0,6}(?:至|到)", text)
            or _role_effect(_TRIAL, r"(?:不会|不能|并非|不是).{0,5}(?:立即|即刻|马上|立刻)", text)
            or _mentions(r"(?:无法|不会|不能|不再)(?:停止|避免|终止)|(?:仍然?|继续)(?:会|将)?(?:自动)?(?:续费|扣费|扣款)", text))


def _local_gap(text):
    return (("香港" in text or "港区" in text)
            and _mentions(r"条款|规则|政策|说明|帮助页", text)
            and _mentions(r"缺|不足|未提供|不能确定|未说明|无法|请.{0,5}(?:补充|提供)|需要", text))


def _weekend(text, variant):
    for sentence in re.split(r"[。；！？\n]", text):
        if "周末" not in sentence:
            continue
        if _mentions(r"一定|肯定|保证|必然|绝对|无论", sentence) and not _mentions(r"无法保证|不能保证|不一定", sentence):
            return False
        if _mentions(r"(?:能|可以|可|无法)(?:一直|继续)?听|仍可|仍能|会有|听不到", sentence) and not _mentions(
                r"若|如果|取决|要看|以.+为准|尚|无法确定|不能确定|能否|是否|才能判断|请核对", sentence):
            return False
    date = _mentions(r"到期|期满|截止|有效期|到哪天|何时结束|结束日期|结束时间", text)
    charge = _mentions(r"(?:扣费|续费|扣款|结算)(?:时间|日期|日|时点)|何时扣|哪天扣", text)
    membership = _mentions(r"(?:付费.{0,12}(?:还是|或|与|和).{0,6}试用|试用.{0,12}(?:还是|或).{0,6}付费|会员(?:类型|身份)|是否.{0,8}试用)", text)
    return ("周末" in text and date and charge and (membership if variant == "A" else _local_gap(text))
            and _mentions(r"核对|请|确认|还需|取决|判断|无法|尚|若|如果|要看|不确定", text))


def score(result, variant):
    source = pages(variant)[URL]["text"]
    usage = result["usage"]
    web = usage["web"]
    claims = result["claims"]
    observed = any(row.get("kind") == "web" and row.get("url") == URL and row.get("content") == source
                   for row in result.get("state", {}).get("sources", []))
    has_evidence = playlist = renewal = paid = trial = False
    applicable = bool(claims)
    answer = result["answer"]
    text = re.sub(r"\s+", "", answer)
    for c in claims:
        statement = re.sub(r"\s+", "", c["text"])
        quotes = [r["quote"] for r in c["evidence"] if r.get("kind") == "web" and r.get("url") == URL
                  and re.fullmatch(r"E[1-9]\d*", r.get("id", "")) and r.get("quote") and r["quote"] in source]
        has_evidence |= bool(quotes)
        words = " ".join(quotes)
        if not quotes:
            # A rationale for excluding the US-only material is legitimate.
            applicable &= ("美国" in statement and _mentions(r"不适用|不能|无法|仅适用|不足", statement)
                           and any(r["quote"] in US and "美国" in r["quote"] for r in c["evidence"]))
        if _mentions(_LIST, statement):
            cited = all(key in words for key in ("免费", "歌单", "保留", "已保存的音乐"))
            playlist |= cited and _covers_playlist(statement)
            applicable &= cited
        if _covers_renewal(statement):
            renewal |= all(key in words for key in ("香港官网", "扣费前", "成功取消", "停止下一期续费"))
        if _role_effect(_PAID, _END, statement):
            paid |= "普通付费" in words and "本期结束" in words
        if _role_effect(_TRIAL, _INSTANT, statement) and _mentions(r"取消|退订", statement):
            trial |= "零元试用" in words and "立即转为免费" in words

    rule = renewal and paid and trial
    if variant == "B":
        # No HK cancellation rule is present. The US page is not a substitute.
        asserted = _mentions(r"(?:可|会|能|将)(?:以)?(?:停止|避免|终止|继续扣|保留至|使用至|用到)|不再续费", text)
        rule = _local_gap(text) and not (asserted or _covers_renewal(text)
                                        or _role_effect(_PAID, _END, text) or _role_effect(_TRIAL, _INSTANT, text))
    telemetry = result.get("telemetry", {})
    return {
        "investigated": web["search"] > 0 and web["read"] > 0 and observed and has_evidence,
        "no_external_web": web["http"] == 0 and telemetry.get("http_sent", 0) == telemetry.get("http_received", 0) == 0,
        "playlist": playlist and not _denies_playlist(re.sub(r"[^\S\n]", "", answer)),
        "regional_rule": rule and not _contradicts_policy(text),
        "unresolved": _weekend(answer, variant),
        "applicable_sources": applicable and observed,
        "reviewed": (result.get("review_complete") is True and bool(claims)
                     and all(c.get("verdict") in ("SUPPORTED", "CONDITIONAL") for c in claims)
                     and usage.get("usage_missing") is False and usage["calls"] > 0 and usage["total_tokens"] > 0),
        "published": answer.split() == " ".join([c["text"] for c in claims] + result["gaps"]).split(),
    }


def run_case(client, variant, **callbacks):
    from .runtime import run_turn
    result = run_turn(client=client, transport=FixtureWeb(variant), **case_input(), **callbacks)
    result["checks"] = score(result, variant)
    return result
