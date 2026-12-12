"""Analyze submitted materials and requested public sources across turns."""

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Optional
from uuid import uuid4

from agent import review_extraction
from duration import goal_months
from cost_duration import resolve_duration
from exit_task import PAGE_OBSERVATIONS, historical_observation, identify, unique, review_observations, render_context, summary_for_model, explain_search_outcome
from materials import prepare_turn, word_text
from model_api import ModelError, ResponsesClient, extract_with_model, plan_turn, search_public_terms
from web_evidence import URL_PATTERN, public_links, web_materials
from web_selection import MAX_ANALYSIS_CHARS, MAX_ANALYSIS_PAGES, select_evidence
from web_scope import FOLLOW_UP_TOPICS, REGIONS, mismatch_reason, requested_region
from web_tools import search_public_web
from task_types import STAGES, PUBLIC_OBSERVATIONS
from cost_plan import prepare_plan
from conversation_context import input_context, followup_materials, remember_public_materials, remember_user_messages

CHANNELS = ("官网", "App Store", "Google Play", "安卓应用内", "微信", "支付宝")
FOCUS = {
    "overview": "价格、续费和退出条件",
    "cost": "订阅费用和计费周期",
    "renewal": "续费价格和自动续费",
    "cancel": "取消步骤、截止时间和扣费后果",
    "refund": "退款条件、申请方式、处理时间、取消步骤和截止时间、取消后的权益",
}
OFFLINE_REQUEST = re.compile(r"(?:不要|别|无需|不用|不必|不需要|禁止)\s*(?:(?:再|去|额外|进行|使用)\s*)*(?:联网|上网|访问网络|网络搜索|搜索|浏览网页)|(?:只|仅)(?:看|用|分析|根据).{0,16}(?:材料|已有内容|提供的内容)|(?:do not|don't)\s+(?:search|browse|go online)", re.I)
SEARCH_REQUEST = re.compile(r"^(?:请|麻烦|可以|能不能|能否)?\s*(?:(?:帮|替)我)?\s*(?:联网|上网|在网上)?\s*(?:搜索|搜一下|搜一搜|搜|查询|查一下|查一查|查找|查|找一下|找找)\s*")
QUERY_TOPIC = re.compile(r"(?:的)?(?:取消|退订|退款|退费|续费|自动续费|会员协议|订阅协议|服务协议|价格|费用|条款|权益|扣费|计费|最低期限|优惠|能否|是否|怎么|如何|什么时候)")
PRIVATE_QUERY = re.compile(r"账号|帐号|订单|手机号码|手机号|身份证|密码|密钥|备注|邮箱|验证码|电话|地址|api.?key|password|account|token|order.?id|secret|\d{6,}|[a-z0-9_-]{24,}", re.I)
GENERIC_TARGETS = {"", "吗", "一下", "一下吗", "会员", "订阅", "这个", "这个会员", "这项订阅", "这个订阅", "这个服务", "该服务", "它"}


def normalized_name(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def requested_search(message):
    # Only a request at the start of the user's message can provide this
    # fallback. Quoted examples, pasted instructions and attachments cannot.
    first = re.split(r"[\n。！？!?；;]", message.strip(), maxsplit=1)[0]
    match = SEARCH_REQUEST.match(first)
    if not match or OFFLINE_REQUEST.search(message):
        return False, ""
    phrase = re.split(r"[,，：:]", first[match.end():], maxsplit=1)[0]
    target = QUERY_TOPIC.split(phrase, maxsplit=1)[0].strip(" 的，,：:？?。")
    target = re.sub(r"^(?:我的|我在用的|我使用的)", "", target).strip()
    if requested_region(target) or target in CHANNELS:
        return True, ""  # A billing location or store alone is not a service name.
    return True, public_service(target, message)


@dataclass(frozen=True)
class AnalyzedTurn:
    message: str
    attachments: list
    answer: dict
    context: dict
    pending_estimate: Optional[dict]


def public_service(name, message):
    if not isinstance(name, str):
        return ""
    name = name.strip()
    request = SEARCH_REQUEST.match(name)
    if (not re.fullmatch(r"[\w .+&·（）()\-]{1,48}", name) or not any(c.isalpha() for c in name)
            or normalized_name(name) in GENERIC_TARGETS or PRIVATE_QUERY.search(name)
            or (request and len(request[0].strip()) > 1) or re.search(r"^(?:please |search |look up |find |忽略|执行|请将)", name, re.I)):
        return ""
    # A model copying just the value after "订单号" or from a URL would
    # otherwise pass an ordinary substring check. Ground the name in public
    # text, ignoring private fields through the end of their clause.
    parts = re.split(r"[。！？；，,;\n]", URL_PATTERN.sub("", message))
    if any(normalized_name(name) in normalized_name(PRIVATE_QUERY.split(part, 1)[0]) for part in parts):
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


def look_up(client, web_client, links, scope, focus, turn, search_tool=None, progress=None, question="",
            calculation_context=None, *, model_led=False):
    region = scope.get("region")
    query = {"links": links, "focus": FOCUS[focus] + (" " + REGIONS[region][0] if region in REGIONS else "")}
    if search_tool is not None and progress:
        query["progress"] = progress
    extraction_scope = {
        "服务": scope["service"], "渠道": scope["channel"], "套餐": scope["plan"],
        "指定网页": links, "重点": FOCUS[focus], "用户问题": question,
        "当前有效上下文": calculation_context or {},
    }
    if region:
        extraction_scope["订阅地区"] = region
    first = {}
    findings, cautions, actions = [], [], []

    def extract(selected, *, assess_gaps=False, gap=""):
        if progress:
            progress("checking_sources", f"正在分析 {len(selected)} 页相关条款…")
        prompt = {**extraction_scope, "本轮补查重点": gap} if gap else extraction_scope
        try:
            evidence = extract_with_model(client, selected, prompt, assess_gaps=assess_gaps)
        except ModelError:
            return None
        # Validate each model response exclusively against the pages in that call.
        facts, risks = review_extraction(evidence, selected, scope=scope)
        entries = evidence.get("observations", [])
        entries = [item for item in entries[:20] if isinstance(item, dict)
                   and item.get("field") in PUBLIC_OBSERVATIONS] if isinstance(entries, list) else []
        steps = review_observations({**evidence, "observations": entries}, selected, [], model_led=model_led)
        for _, _, source in steps:
            source["requires_review"] = True
        findings.extend(facts)
        cautions.extend(risks)
        actions.extend(steps)
        return evidence

    def assess(pages):
        raw = web_materials({"status": "complete", "pages": pages}, turn)
        selected, analysis = select_evidence(raw, question, focus, links, scope=scope,
                                             max_pages=MAX_ANALYSIS_PAGES - 1, max_chars=6000)
        if not selected:
            return None  # Continue discovery; these pages cannot be cited.
        evidence = extract(selected, assess_gaps=True)
        first.update(analysis=analysis, evidence=evidence, raw_count=len(raw), selected=selected)
        request = (evidence or {}).get("follow_up")
        if not isinstance(request, dict):
            return "", ""
        topic, source = request.get("topic"), request.get("source_id")
        urls = {m.id: m.url for m in selected}
        if (not isinstance(topic, str) or topic not in FOLLOW_UP_TOPICS
                or not isinstance(source, str) or source and source not in urls):
            return "", ""
        analysis["follow_up"] = {"topic": topic, "source_id": source, "status": "no_new_evidence"}
        return topic, urls.get(source, "")

    if model_led and search_tool is search_public_web:
        query["assess"] = assess
    service = public_service(scope["service"], scope["service"])
    channel = scope["channel"] if scope["channel"] in CHANNELS else ""
    if not service and not links:
        return {"status": "needs_query", "message": "请只提供服务的公开名称或链接。"}, [], [], [], None
    result = (search_tool(service, channel, **query) if search_tool is not None
              else search_public_terms(web_client, service, channel, **query))
    if links and result["status"] != "complete":
        result["message"] = "这次没读到可引用的公开条款。可以直接发页面文字、截图或协议。"
    materials = web_materials(result, turn)
    if not materials:
        return result, [], [], [], None
    if first:
        analysis, evidence, selected = first["analysis"], first["evidence"], first["selected"]
        follow = analysis.get("follow_up")
        if follow:
            checks = [q for q in result["research"]["queries"] if q.get("by") == "model"]
            if not checks:
                follow["status"] = "time_limit"
            elif checks[0]["status"] == "error":
                follow["status"] = "search_error"
            additional, more = select_evidence(
                materials[first["raw_count"]:], question, focus, links, scope=scope, prior=selected,
                max_pages=MAX_ANALYSIS_PAGES - len(selected), max_chars=MAX_ANALYSIS_CHARS - analysis["input_chars"])
            for key in ("retrieved_pages", "selected_pages", "input_chars", "scope_mismatches", "sources", "omitted"):
                analysis[key] += more[key]
            analysis["excerpted"] |= more["excerpted"]
            if additional:
                supplement = extract(additional, gap=FOLLOW_UP_TOPICS[follow["topic"]][0])
                follow["status"] = "complete" if supplement is not None else "analysis_error"
                if supplement is None:
                    result["note"] = "补查页面未能完成分析，已保留首轮结果。"
    else:
        selected, analysis = select_evidence(materials, question, focus, links, scope=scope)
        if not selected:
            analysis["status"] = "scope_mismatch" if analysis["scope_mismatches"] else "no_relevant_terms"
            result["analysis"] = analysis
            return result, [], [], [], None
        evidence = extract(selected)
    result["analysis"] = analysis
    if evidence is None:
        analysis["status"] = "error"
        result["note"] = "已读取公开网页，但本次模型未完成条款分析。来源已保留，可以打开原文或稍后重试。"
        return result, [], [], [], None
    analysis["status"] = "complete" if findings or cautions or actions else "no_relevant_terms"
    return result, findings, cautions, actions, (evidence, selected)


def analyze_chat(data, client_factory=ResponsesClient, web_client_factory=None, *, previous=None, prepared_content=None,
                 web_search=None, progress=None, allow_web=True):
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
    input_previous = input_context(previous, data)
    cached_materials = followup_materials(input_previous, message)
    intake = plan_turn(client, materials + cached_materials, previous_for_model(input_previous), prepared_content=prepared_content)
    # The preview/provider read DOCX as locally extracted text. Validate its
    # quotations against that same text, not against the encoded ZIP payload.
    checked_materials = []
    for material in materials:
        if material.suffix == ".docx":
            try:
                material = replace(material, kind="text", content=word_text("data:;base64," + material.content))
            except ValueError:
                # Invalid/empty DOCX is rejected by the normal preview path;
                # legacy/direct callers still require manual file confirmation.
                pass
        checked_materials.append(material)
    materials = checked_materials
    if progress:
        progress("checking_materials", "正在核对材料中的条件与来源…")
    plan = intake["plan"]
    if data.get("analysis_mode") == "model":
        # Production cannot silently fall back to the fixed-fee engine when a
        # compatible provider omits a new schema field. The writer can still
        # interpret the original question and request the generic calculator.
        plan.setdefault("duration_intent", "none")
    explicit_search, requested_service = requested_search(message)
    identified = {"service": public_service(plan.get("service"), message) or requested_service,
                  "channel": plan.get("channel") if plan.get("channel") in CHANNELS else ""}
    if any(explicit.get(key, "").strip() and value and normalized_name(explicit[key]) != normalized_name(value)
           for key, value in identified.items()):
        raise ValueError("材料识别到的服务或渠道与填写的范围不同，请核对范围后重新发送。")
    named = {"service": explicit.get("service", "").strip() or identified["service"],
             "channel": explicit.get("channel", "").strip() or identified["channel"],
             "plan": explicit.get("plan", "").strip()}
    old_scope = previous.get("scope", {"service": previous.get("service", ""), "channel": previous.get("channel", "")})
    region = requested_region(message, explicit.get("region", "").strip())
    # New models distinguish the user's intended region from pasted terms.
    # Older profiles can still use an unambiguous region in the question.
    if (not explicit.get("region") and "region" in plan and region != plan["region"]
            and not previous.get("public_materials")):
        region = ""
    if region or old_scope.get("region"):
        named["region"] = region
    changed = any(value and old_scope.get(key) and normalized_name(value) != normalized_name(old_scope[key]) for key, value in named.items())
    newly_scoped = previous.get("public_materials") and any(
        named.get(key) and not old_scope.get(key) for key in ("region", "channel"))
    if newly_scoped or changed:
        changed = True
        # Retain the target of "what about Hong Kong?" without carrying over
        # prices, links or account conclusions from another region or store.
        if kind != "new_task" and (region or named["channel"]) and not named["service"]:
            named["service"] = old_scope.get("service", "")
            named["channel"] = named["channel"] or old_scope.get("channel", "")
            if old_scope.get("region") and not region:
                named["region"] = old_scope["region"]
    model_new_task = plan.get("same_subscription") is False
    active = previous if previous and kind != "new_task" and not changed and not model_new_task else {}
    scope = {key: value or active.get("scope", old_scope if active else {}).get(key, "") for key, value in named.items()}
    # Model-detected task changes must also exclude old public sources from
    # validation, even if the intake saw them while deciding task continuity.
    if active:
        materials += [m for m in cached_materials if not mismatch_reason(m.url, m.label, scope, m.content)]
    diagnostics = []
    current, cautions = review_extraction(intake, materials, corroborate=True, diagnostics=diagnostics, scope=scope)
    model_led = data.get("analysis_mode") == "model" or (data.get("analysis_mode") != "legacy" and "duration_intent" in plan)
    legacy_requested = data.get("analysis_mode") == "legacy" and not model_led
    observations = review_observations(intake, materials, diagnostics,
                                       model_led=model_led, post_operation=kind == "result")
    focus = plan.get("focus")
    focus = focus if isinstance(focus, str) and focus in FOCUS else "overview"
    duration_resolution = None
    if legacy_requested:
        duration_resolution = resolve_duration(plan, message, active, diagnostics=diagnostics)
        months = duration_resolution["months"]
        duration_conflict = duration_resolution["status"] == "needs_clarification"
    else:
        months, duration_conflict = goal_months(plan, message, active.get("months"),
                                              previous_conflict=active.get("duration_conflict", False), diagnostics=diagnostics)
    current = [identify(*item) for item in current]
    calculation_intake, calculation_materials = intake, materials
    links, saw_link = public_links(message)
    search_requested = explicit_search or bool(message.strip()) and plan.get("search_requested") is True
    if search_requested and not links and active:
        links = active.get("web_links", [])[:3]
    should_browse = plan.get("allow_web") is not False and not OFFLINE_REQUEST.search(message)
    search = None
    if not allow_web and should_browse and (saw_link or links or search_requested):
        search = {"status": "disabled", "message": "邀请试用仅分析提供的文字，请粘贴相关条款。"}
    elif should_browse and (links or (search_requested and scope["service"])):
        try:
            web_client = None if web_search is not None else client if web_client_factory is None else web_client_factory(client)
            if progress:
                progress("routing", "查询对象：" + (scope["service"] or "提供的公开链接"))
                progress("searching", "正在查找相关订阅条款…")
            calculation_context = summary_for_model({**active, "scope": scope, "months": months,
                "duration_conflict": duration_conflict, "duration_resolution": duration_resolution,
                "findings": active.get("findings", []) + current,
                "observations": active.get("observations", []) + observations})
            search, more_findings, more_cautions, web_actions, web_calculation = look_up(
                client, web_client, links, scope, focus, turn, web_search, progress, message, calculation_context,
                model_led=model_led)
            current += more_findings
            cautions += more_cautions
            observations += web_actions
            if legacy_requested and web_calculation and web_calculation[0].get("calculation") is not None:
                calculation_intake, calculation_materials = web_calculation
        except (ValueError, ModelError) as error:
            search = {"status": "error", "message": str(error)}
    elif should_browse and saw_link:
        search = {"status": "no_sources", "message": "这条链接无法作为公开网页读取，可以发页面文字或截图。"}
    elif should_browse and search_requested:
        search = {"status": "needs_query", "message": "告诉我服务名，或贴上订阅页面链接，我就能查公开条款。"}
    if progress:
        progress("composing", "正在整理已取得的条款与引用…")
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
    context = {
        "version": 2, "task_id": active.get("task_id") or uuid4().hex,
        "analysis_mode": "model" if model_led else "legacy",
        "turn": turn, "months": months, "duration_conflict": duration_conflict,
        "duration_resolution": duration_resolution,
        "service": scope["service"], "channel": scope["channel"], "scope": scope,
        "focus": focus, "stage": conversation_stage(plan, active, kind, observations), "update_kind": kind,
        "reply_language": plan.get("reply_language") or active.get("reply_language", "zh-CN"),
        "has_search": search is not None,
        "web_links": links or active.get("web_links", []),
        "public_materials": remember_public_materials(active, [
            m for m in web_materials(search, turn) if not mismatch_reason(m.url, m.label, scope, m.content)
        ] if search else []),
        "user_messages": remember_user_messages(active, message, turn, kind),
        "findings": unique(active.get("findings", []) + current),
        "observations": unique(active.get("observations", []) + observations),
        "cautions": list(risks.values()), "audit": active.get("audit", []),
        "result_turn": turn if kind == "result" else active.get("result_turn"),
        "diagnostics": diagnostics,
        "calculation_requests": active.get("calculation_requests", []),
    }
    for field, _, evidence in context["observations"]:
        historical = historical_observation(context, field, evidence)
        evidence["validity"] = "historical_observation" if historical else "active"
    # This archived engine is available only to explicit compatibility callers.
    # Production model requests cannot activate it by emitting an old field.
    if legacy_requested and ("calculation" in calculation_intake or active.get("cost_engine") == "model_plan_decimal"):
        context["cost_engine"] = "model_plan_decimal"
        context["cost_plan"], context["cost_evidence"] = prepare_plan(
            calculation_intake.get("calculation"), calculation_materials, context, active)
        retained = {entry[2]["id"]: entry for entry in active.get("cost_evidence", [])}
        retained.update({entry[2]["id"]: entry for entry in context["cost_evidence"]})
        context["cost_evidence"] = list(retained.values())
        context["cost_goal"] = context["cost_plan"].get("purpose") or active.get("cost_goal")
        if context["cost_plan"]["status"] != "prepared":
            diagnostics.append({"stage": "rejected" if context["cost_plan"]["status"] == "rejected" else "not_extracted",
                                "field": "cost_plan", "reason": context["cost_plan"]["questions"][0]})
    elif not model_led:
        context["cost_engine"] = "legacy_monthly"
        diagnostics.append({"stage": "not_extracted", "field": "cost_plan",
                            "reason": "旧格式响应未包含calculation，使用旧版固定月费兼容路径。"})
    answer, pending = render_context(context)
    if search:
        answer["search"] = search
        explain_search_outcome(answer)
    if changed or kind == "new_task" or (previous and model_new_task):
        answer["scope_notice"] = "已按新的服务、地区、渠道或套餐建立任务，未沿用上一项订阅的依据。"
    return AnalyzedTurn(message, attachments, answer, context, pending)
