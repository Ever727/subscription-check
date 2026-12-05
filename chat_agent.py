"""Analyze submitted materials and requested public sources across turns."""

import re
from dataclasses import dataclass
from typing import Optional
from uuid import uuid4

from agent import review_extraction
from duration import goal_months
from exit_task import PAGE_OBSERVATIONS, identify, unique, review_observations, render_context, summary_for_model
from materials import prepare_turn
from model_api import ModelError, ResponsesClient, extract_with_model, plan_turn, search_public_terms
from web_evidence import public_links, web_materials
from task_types import STAGES, PUBLIC_OBSERVATIONS

CHANNELS = ("官网", "App Store", "安卓应用内", "微信", "支付宝")
FOCUS = {
    "overview": "价格、续费和退出条件",
    "cost": "订阅费用和计费周期",
    "renewal": "续费价格和自动续费",
    "cancel": "取消步骤、截止时间和扣费后果",
    "refund": "退款条件、申请方式、处理时间和取消后的权益",
}
OFFLINE_REQUEST = re.compile(r"(?:^|[\n。！？；，,])\s*(?:请)?(?:不要联网|别联网|不要搜索|只看我发的材料)")


@dataclass(frozen=True)
class AnalyzedTurn:
    message: str
    attachments: list
    answer: dict
    context: dict
    pending_estimate: Optional[dict]


def public_service(name, message):
    if isinstance(name, str):
        name = name.strip()
        if re.fullmatch(r"[\w .+&·（）()\-]{1,48}", name) and any(c.isalpha() for c in name) and name in message:
            return name
    return ""


def previous_for_model(previous):
    return summary_for_model(previous)


def conversation_stage(plan, active, kind, observations):
    if kind == "result":
        return "exit"
    stage = plan.get("stage")
    if isinstance(stage, str) and stage in STAGES and stage != "unknown":
        return stage
    if active.get("stage") in ("before", "active", "exit"):
        return active["stage"]
    if plan.get("focus") == "cancel":
        return "exit"
    states = {value for field, value, _ in observations if field == "renewal_state"}
    if states.intersection(("closed", "processing")):
        return "exit"
    if "active" in states or any(field == "next_billing_at" for field, _, _ in observations):
        return "active"
    return "unknown"


def look_up(client, web_client, links, scope, focus, turn, search_tool=None, progress=None):
    query = {"links": links, "focus": FOCUS[focus]}
    if search_tool is not None and progress:
        query["progress"] = progress
    result = (search_tool(scope["service"], scope["channel"], **query) if search_tool is not None
              else search_public_terms(web_client, scope["service"], scope["channel"], **query))
    if links and result["status"] != "complete":
        result["message"] = "这次没读到可引用的公开条款。可以直接发页面文字、截图或协议。"
    materials = web_materials(result, turn)
    if not materials:
        return result, [], [], []
    if progress:
        progress("checking_sources", f"已取得 {len(materials)} 页正文，正在核对条款与适用条件…")
    try:
        extraction = extract_with_model(client, materials, {
            "服务": scope["service"], "渠道": scope["channel"], "套餐": scope["plan"],
            "指定网页": links, "重点": FOCUS[focus],
        })
        findings, cautions = review_extraction(extraction, materials, scope=scope)
        # Public instructions can support a suggested path, never this user's account state.
        entries = extraction.get("observations", [])
        entries = [item for item in entries[:20] if isinstance(item, dict) and item.get("field") in PUBLIC_OBSERVATIONS] if isinstance(entries, list) else []
        actions = review_observations({"observations": entries[:8]}, materials, [])
        for _, _, evidence in actions:
            evidence["requires_review"] = True
    except ModelError:
        result["note"] = "已找到可查看的公开资料，请打开来源确认具体条款。"
        return result, [], [], []
    return result, findings, cautions, actions


def analyze_chat(data, client_factory=ResponsesClient, web_client_factory=None, *, previous=None, prepared_content=None,
                 web_search=None, progress=None):
    if data.get("consent") is not True:
        raise ValueError("请先预览并确认要发送给模型的材料。")
    previous = previous or {}
    turn = previous.get("turn", 0) + 1
    message, materials, attachments = prepare_turn(data, turn)
    kind = data.get("update_kind", "supplement")
    if kind not in ("supplement", "correction", "result", "new_task"):
        raise ValueError("请选择这次材料的用途。")
    explicit = data.get("scope", {})
    if not isinstance(explicit, dict) or any(not isinstance(v, str) or len(v) > 80 for v in explicit.values()):
        raise ValueError("服务、渠道或套餐名称过长。")
    client = client_factory()
    if progress:
        progress("understanding", "正在理解问题和已提交的材料…")
    intake = plan_turn(client, materials, previous_for_model(previous), prepared_content=prepared_content)
    if progress:
        progress("checking_materials", "正在核对材料中的条件与来源…")
    plan = intake["plan"]
    identified = {"service": public_service(plan.get("service"), message),
                  "channel": plan.get("channel") if plan.get("channel") in CHANNELS else ""}
    if any(explicit.get(key, "").strip() and value and explicit[key].strip().casefold() != value.casefold()
           for key, value in identified.items()):
        raise ValueError("材料识别到的服务或渠道与填写的范围不同，请核对范围后重新发送。")
    named = {"service": explicit.get("service", "").strip() or identified["service"],
             "channel": explicit.get("channel", "").strip() or identified["channel"],
             "plan": explicit.get("plan", "").strip()}
    old_scope = previous.get("scope", {"service": previous.get("service", ""), "channel": previous.get("channel", "")})
    changed = any(value and old_scope.get(key) and value.casefold() != old_scope[key].casefold() for key, value in named.items())
    model_new_task = plan.get("same_subscription") is False
    active = previous if previous and kind != "new_task" and not changed and not model_new_task else {}
    scope = {key: value or active.get("scope", old_scope if active else {}).get(key, "") for key, value in named.items()}
    diagnostics = []
    current, cautions = review_extraction(intake, materials, corroborate=True, diagnostics=diagnostics, scope=scope)
    observations = review_observations(intake, materials, diagnostics)
    focus = plan.get("focus")
    focus = focus if isinstance(focus, str) and focus in FOCUS else "overview"
    links, saw_link = public_links(message)
    search_requested = bool(message.strip()) and plan.get("search_requested") is True
    if search_requested and not links and active:
        links = active.get("web_links", [])[:3]
    should_browse = plan.get("allow_web") is not False and not OFFLINE_REQUEST.search(message)
    search = None
    if should_browse and (links or (search_requested and scope["service"])):
        try:
            web_client = None if web_search is not None else client if web_client_factory is None else web_client_factory(client)
            if progress:
                progress("searching", "正在查找相关订阅条款…")
            search, more_findings, more_cautions, web_actions = look_up(client, web_client, links, scope, focus, turn, web_search, progress)
            current += more_findings
            cautions += more_cautions
            observations += web_actions
        except (ValueError, ModelError) as error:
            search = {"status": "error", "message": str(error)}
    elif should_browse and saw_link:
        search = {"status": "no_sources", "message": "这条链接无法作为公开网页读取，可以发页面文字或截图。"}
    elif should_browse and search_requested:
        search = {"status": "needs_query", "message": "告诉我服务名，或贴上订阅页面链接，我就能查公开条款。"}
    if progress:
        progress("composing", "正在整理回答、引用与待确认条件…")
    current = [identify(*item) for item in current]
    if kind in ("correction", "result"):
        for field, _, source in current + observations:
            if kind == "correction" or field in PAGE_OBSERVATIONS:
                source["requires_review"] = True
                source["provenance"] = "user_correction" if kind == "correction" else "post_operation_material"
    risks = {item.get("id", str(index)): item for index, item in enumerate(active.get("cautions", []))}
    for item in cautions:
        item["id"] = identify(item["kind"], item["condition"], item["evidence"])[2]["id"]
        risks[item["id"]] = item
    months, duration_conflict = goal_months(plan, message, active.get("months"),
                                          previous_conflict=active.get("duration_conflict", False), diagnostics=diagnostics)
    context = {
        "version": 2, "task_id": active.get("task_id") or uuid4().hex,
        "turn": turn, "months": months, "duration_conflict": duration_conflict,
        "service": scope["service"], "channel": scope["channel"], "scope": scope,
        "focus": focus, "stage": conversation_stage(plan, active, kind, observations), "update_kind": kind,
        "has_search": search is not None,
        "web_links": links or active.get("web_links", []),
        "findings": unique(active.get("findings", []) + current),
        "observations": unique(active.get("observations", []) + observations),
        "cautions": list(risks.values()), "audit": active.get("audit", []),
        "result_turn": turn if kind == "result" else active.get("result_turn"),
        "diagnostics": diagnostics,
    }
    for field, _, evidence in context["observations"]:
        historical = field in PAGE_OBSERVATIONS and evidence.get("turn", 0) < (context.get("result_turn") or 0)
        evidence["validity"] = "historical_observation" if historical else "active"
    answer, pending = render_context(context)
    if search:
        answer["search"] = search
    if changed or kind == "new_task" or (previous and model_new_task):
        answer["scope_notice"] = "已按新的服务、渠道或套餐建立任务，未沿用上一项订阅的依据。"
    return AnalyzedTurn(message, attachments, answer, context, pending)
