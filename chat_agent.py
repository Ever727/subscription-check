"""Analyze only submitted materials, carrying explicit evidence across turns."""

import re
from dataclasses import dataclass
from typing import Optional
from uuid import uuid4

from agent import review_extraction
from exit_task import identify, unique, review_observations, render_context, summary_for_model
from materials import prepare_turn
from model_api import ModelError, ResponsesClient, plan_turn, search_public_terms

CHANNELS = ("官网", "App Store", "安卓应用内", "微信", "支付宝")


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


def goal_months(plan, message, previous):
    months, quote = plan.get("months"), plan.get("duration_quote")
    if type(months) is int and 1 <= months <= 24 and isinstance(quote, str) and "月" in quote and quote in message:
        return months
    return previous


def previous_for_model(previous):
    return summary_for_model(previous)


def analyze_chat(data, client_factory=ResponsesClient, web_client_factory=None, *, previous=None, prepared_content=None):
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
    intake = plan_turn(client, materials, previous_for_model(previous), prepared_content=prepared_content)
    plan = intake["plan"]
    named = {"service": explicit.get("service", "").strip() or public_service(plan.get("service"), message),
             "channel": explicit.get("channel", "").strip() or (plan.get("channel") if plan.get("channel") in CHANNELS else ""),
             "plan": explicit.get("plan", "").strip()}
    old_scope = previous.get("scope", {"service": previous.get("service", ""), "channel": previous.get("channel", "")})
    changed = any(value and old_scope.get(key) and value.casefold() != old_scope[key].casefold() for key, value in named.items())
    model_new_task = plan.get("same_subscription") is False and kind == "supplement"
    active = previous if previous and kind != "new_task" and not changed and not model_new_task else {}
    scope = {key: value or active.get("scope", old_scope if active else {}).get(key, "") for key, value in named.items()}
    diagnostics = []
    current, cautions = review_extraction(intake, materials, corroborate=True, diagnostics=diagnostics)
    observations = review_observations(intake, materials, diagnostics)
    current = [identify(*item) for item in current]
    if kind in ("correction", "result"):
        for field, _, source in current + observations:
            if kind == "correction" or field in ("renewal_state", "observed_at"):
                source["requires_review"] = True
                source["provenance"] = "user_correction" if kind == "correction" else "post_operation_material"
    risks = {item.get("id", str(index)): item for index, item in enumerate(active.get("cautions", []))}
    for item in cautions:
        item["id"] = identify(item["kind"], item["condition"], item["evidence"])[2]["id"]
        risks[item["id"]] = item
    context = {
        "version": 2, "task_id": active.get("task_id") or uuid4().hex,
        "turn": turn, "months": goal_months(plan, message, active.get("months")),
        "service": scope["service"], "channel": scope["channel"], "scope": scope,
        "focus": plan.get("focus", "overview"), "update_kind": kind,
        "findings": unique(active.get("findings", []) + current),
        "observations": unique(active.get("observations", []) + observations),
        "cautions": list(risks.values()), "audit": active.get("audit", []),
        "result_turn": turn if kind == "result" else active.get("result_turn"),
        "diagnostics": diagnostics,
    }
    for field, _, evidence in context["observations"]:
        historical = field in ("renewal_state", "observed_at") and evidence.get("turn", 0) < (context.get("result_turn") or 0)
        evidence["validity"] = "historical_observation" if historical else "active"
    answer, pending = render_context(context)
    if "http://" in message or "https://" in message or plan.get("search_requested"):
        answer["material_notice"] = "本轮不会自动搜索或打开链接。请粘贴适用的官方页面文字，或提供截图。"
    if changed or kind == "new_task" or (previous and model_new_task):
        answer["scope_notice"] = "已按新的服务、渠道或套餐建立任务，未沿用上一项订阅的依据。"
    return AnalyzedTurn(message, attachments, answer, context, pending)
