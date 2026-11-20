"""Run a conversational subscription check with optional public web tools."""

import re

from agent import review_extraction, seal, sign_estimate, unseal
from materials import prepare_turn
from model_api import ModelError, ResponsesClient, extract_with_model, plan_turn, search_public_terms
from subscription import FIELDS, check_conditions
from web_evidence import public_links, web_materials


CONTEXT_LIMIT = 400_000
CONTEXT_SECONDS = 2 * 60 * 60
CHANNELS = ("官网", "App Store", "安卓应用内", "微信", "支付宝")
FOCUS = {
    "overview": "价格、续费和退出条件",
    "cost": "订阅费用和计费周期",
    "renewal": "续费价格和自动续费",
    "cancel": "取消步骤、截止时间和扣费后果",
}
FOCUS_FIELDS = {
    "cancel": ("取消截止时间", "取消后的扣费", "自动续费"),
    "renewal": ("自动续费", "续费价格", "计费周期"),
}
OFFLINE_REQUEST = re.compile(r"(?:^|[\n。！？；，,])\s*(?:请)?(?:不要联网|别联网|不要搜索|只看我发的材料)")


def public_service(name, message):
    if isinstance(name, str):
        name = name.strip()
        if (re.fullmatch(r"[\w .+&·（）()\-]{1,48}", name)
                and any(char.isalpha() for char in name)
                and name in message):
            return name
    return ""


def goal_months(plan, message, previous):
    months, quote = plan.get("months"), plan.get("duration_quote")
    if type(months) is int and 1 <= months <= 24 and isinstance(quote, str) and "月" in quote and quote in message:
        return months
    return previous


def look_up(client, web_client, links, service, channel, focus, turn):
    try:
        result = search_public_terms(web_client, service, channel, links=links, focus=FOCUS[focus])
    except ModelError as error:
        return {"status": "error", "message": str(error)}, [], []
    if links and result["status"] != "complete":
        result["message"] = "这次没读到可引用的公开条款。可以直接发页面文字、截图或协议。"
    materials = web_materials(result, turn)
    if not materials:
        return result, [], []
    try:
        scope = {"服务": service, "渠道": channel, "指定网页": links, "重点": FOCUS[focus]}
        extraction = extract_with_model(client, materials, scope)
        findings, cautions = review_extraction(extraction, materials)
    except ModelError:
        result["note"] = "已找到可查看的公开资料，请打开来源确认具体条款。"
        return result, [], []
    return result, findings, cautions


def remember(findings, cautions, turn, months, service, channel):
    # Keep the newest copy of each cited condition. History carries evidence, not uploaded files.
    distinct = {}
    for field, value, evidence in reversed(findings):
        key = (field, value, evidence["source"], evidence["quote"], evidence.get("url"))
        distinct.setdefault(key, (field, value, evidence))
    memory = {
        "turn": turn, "months": months, "service": service, "channel": channel,
        "findings": list(reversed(list(distinct.values())[:44])),
        "cautions": cautions[-8:],
    }
    return seal("conversation", memory, CONTEXT_SECONDS)


def get_previous(token):
    if not token:
        return {}
    previous = unseal(token, "conversation", CONTEXT_LIMIT)
    if previous is None:
        raise ValueError("这段对话的上下文已过期。请点「新对话」再发送材料。")
    return previous


def previous_for_model(previous):
    if not previous:
        return {}
    terms = {}
    for field, value, _ in previous["findings"]:
        label, _, display, _ = FIELDS[field]
        values = terms.setdefault(label, [])
        rendered = display(value)
        if rendered not in values and len(values) < 3:
            values.append(rendered)
    return {
        "服务": previous["service"], "渠道": previous["channel"],
        "计划使用月数": previous["months"], "已提取条件": terms,
    }


def prioritize(result, focus):
    priority = FOCUS_FIELDS.get(focus, ())
    if priority:
        grouped = sorted(result["facts"], key=lambda fact: priority.index(fact["label"]) if fact["label"] in priority else len(priority))
        result["facts"] = grouped
        result["questions"] = [fact["question"] for fact in grouped if fact["label"] in priority and fact.get("question")]


def analyze_chat(data, client_factory=ResponsesClient, web_client_factory=None):
    if data.get("consent") is not True:
        raise ValueError("请通过对话框发送需要模型分析的订阅材料。")
    previous = get_previous(data.get("context"))
    turn = previous.get("turn", 0) + 1
    message, materials = prepare_turn(data, turn)
    client = client_factory()
    intake = plan_turn(client, materials, previous_for_model(previous))
    plan = intake["plan"]
    named_service = public_service(plan.get("service"), message)
    named_channel = plan.get("channel")
    if named_channel not in CHANNELS:
        named_channel = ""
    changes_service = named_service and previous.get("service") and named_service.casefold() != previous["service"].casefold()
    changes_channel = named_channel and previous.get("channel") and named_channel != previous["channel"]
    continuing = bool(previous) and plan.get("same_subscription") is True and not (changes_service or changes_channel)
    active = previous if continuing else {}
    service = named_service or active.get("service", "")
    channel = named_channel or active.get("channel", "")
    months = goal_months(plan, message, active.get("months"))
    focus = plan.get("focus")
    focus = focus if isinstance(focus, str) and focus in FOCUS else "overview"

    findings, cautions = review_extraction(intake, materials, corroborate=True)
    findings = active.get("findings", []) + findings
    cautions = active.get("cautions", []) + cautions
    links, saw_link = public_links(message)
    search_requested = bool(message.strip()) and plan.get("search_requested") is True
    should_browse = plan.get("allow_web") is not False and not OFFLINE_REQUEST.search(message)
    search = None
    if should_browse and (links or (search_requested and service)):
        try:
            web_client = client if web_client_factory is None else web_client_factory(client)
        except (ValueError, ModelError) as error:
            search = {"status": "error", "message": str(error)}
        else:
            search, more_findings, more_cautions = look_up(client, web_client, links, service, channel, focus, turn)
            findings += more_findings
            cautions += more_cautions
    elif should_browse and saw_link:
        search = {"status": "no_sources", "message": "这条链接无法作为公开网页读取，可以发页面文字或截图。"}
    elif should_browse and search_requested:
        search = {"status": "needs_query", "message": "告诉我服务名，或贴上订阅页面链接，我就能查公开条款。"}

    evidence_text = [(source["source"], source["quote"]) for _, _, source in findings]
    result = check_conditions(evidence_text, months or 1, findings, cautions, example=months is None, extract_rules=False)
    prioritize(result, focus)
    result.update({
        "turn": turn,
        "duration_explicit": months is not None,
        "service": service,
        "cautions": cautions,
        "context": remember(findings, cautions, turn, months, service, channel),
    })
    if not findings and not cautions:
        result["facts"] = []
        result["questions"] = [] if search else ["贴一段订阅条款、截图或文件，我可以帮你核对费用、续费和取消条件。"]
    if search:
        result["search"] = search
    if result["estimate"] and any(fact["status"] == "review" for fact in result["facts"]):
        result["review_token"] = sign_estimate(result["estimate"])
        result["estimate"] = None
    return result
