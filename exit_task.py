"""Evidence review and presentation across the subscription lifecycle.

No account operations, date arithmetic, or implicit 'closed => no obligations'.
"""

from copy import deepcopy
from hashlib import sha256
import json
import re

from agent import evidence_for, read_model_value, SEPARATE_PRODUCT_BILLING
from subscription import FIELDS, check_conditions
from task_types import STAGES, TASK_FIELDS, PUBLIC_OBSERVATIONS
from evidence_scope import annotate_scope, display_evidence, source_quote
from cost_plan import execute_plan, invalidate_for_selection
from cost_duration import clarification_question


PATTERNS = {
    "closed": r"(?:自动续费|续费服务|续订).{0,10}(?:已关闭|已取消|关闭成功)|(?:已关闭|已取消|关闭成功).{0,8}(?:自动续费|续费服务|续订)",
    "active": r"(?:自动续费|续费服务|续订).{0,10}(?:已开启|仍开启|开启中|已开通)|(?:已开启|已开通).{0,8}(?:自动续费|续费服务|续订)",
    "processing": r"(?:关闭|取消|申请).{0,12}(?:处理中|待处理|审核中)",
    "retained": r"(?:关闭|取消).{0,50}(?:权益|会员).{0,20}(?:保留|继续|有效|不受影响)|(?:关闭|取消).{0,16}不影响.{0,16}(?:权益|会员)",
    "ends": r"(?:关闭|取消).{0,40}(?:权益|会员).{0,12}(?:失效|终止|停止)|(?:权益|会员).{0,16}(?:立即失效|立即终止)",
    "remaining": r"(?:仍需|还需|尚需).{0,25}(?:支付|付款|付费)|(?:剩余|未付|待付).{0,15}(?:\d+\s*元|\d+\s*个月|账单)|(?:仍有|尚有|存在|还有).{0,12}(?:未付账单|付款义务)|(?:未付|待付)账单\s*[:：]\s*\d",
    "none": r"(?:无|没有)(?:任何)?剩余(?:付款|付费|支付)义务|(?:无需|不需)再支付任何费用",
}
PAGE_OBSERVATIONS = ("renewal_state", "observed_at", "next_billing_at", "entitlement", "entitlement_end")
DIRECT_RETAINED = re.compile(r"(?:本期|当前)(?:已付(?:费)?)?(?:会员权益|会员|权益)(?:继续有效|仍然?有效|予以保留|保留)")
UNCERTAIN_ENTITLEMENT = re.compile(r"如果|假如|假设|若|可能|预计|希望|想要|尚未|并未|未能|未必|不一定|\b(?:if|may|might)\b", re.I)
ACTION_VERB = re.compile(r"进入|点击|打开|选择|设置|联系|前往|向.{0,60}(?:提出|申请)|\b(?:open|select|tap|click|go to|contact|reach out|follow|submit|request)\b", re.I)


def evidence_id(field, value, evidence):
    data = [field, value, evidence.get("turn"), evidence.get("source_id"), evidence.get("quote")]
    return sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:24]


def identify(field, value, evidence):
    evidence = deepcopy(evidence)
    evidence.setdefault("id", evidence_id(field, value, evidence))
    evidence.setdefault("provenance", "submitted_material")
    return (field, value, evidence)


def review_observations(extracted, materials, diagnostics, *, model_led=False, post_operation=False):
    sources = {item.id: item for item in materials}
    observations = []
    entries = list(extracted.get("observations", []))
    # Foreign prices or incorrectly typed values cannot enter the RMB
    # calculator, but their verified original price sentence is still useful.
    entries += [{**entry, "field": "pricing_terms", "value": entry["quote"]}
                for entry in extracted.get("findings", []) if isinstance(entry, dict)
                and entry.get("field") in ("first_price", "renewal_price")
                and isinstance(entry.get("quote"), str)
                and read_model_value(entry["field"], entry.get("value"), entry["quote"]) is None]
    # Preserve an independently billed product as a cited policy statement,
    # even when extraction put it in the risk array. It is not a mandatory fee
    # on the user's subscription. Run the normal quote/injection checks below.
    entries += [{**entry, "field": "policy_terms", "value": entry["quote"]}
                for entry in extracted.get("cautions", []) if isinstance(entry, dict)
                and entry.get("kind") == "extra_fee" and isinstance(entry.get("quote"), str)
                and SEPARATE_PRODUCT_BILLING.search(entry["quote"])]
    for entry in entries:
        evidence = evidence_for(entry, sources)
        field = entry.get("field") if isinstance(entry, dict) else None
        value = entry.get("value") if isinstance(entry, dict) else None
        # A text rule sometimes arrives as its consequence, with "关闭…后"
        # in scope_quote. Restore only the same bounded source sentence and
        # retain it as a rule, never join arbitrary passages into an outcome.
        if evidence and field == "entitlement" and sources[entry["source_id"]].kind == "text":
            text = sources[entry["source_id"]].content
            scope = evidence.get("scope_quote", "")
            if re.search(r"(?:关闭|取消).{0,16}后", scope):
                sentences = re.split(r"(?<=[。！？!?])|\n", text)
                sentence = next((s.strip() for s in sentences if evidence["quote"] in s and scope in s), "")
                if sentence and len(sentence) <= 500:
                    evidence["quote"] = sentence
                    field = "entitlement_terms"
        if evidence and field == "entitlement" and (
            sources[entry["source_id"]].kind == "web" or re.search(r"\bif\b|如果|假如|假设|试用", evidence["quote"] + "\n" + evidence.get("scope_quote", ""), re.I)
        ):
            # Conditional benefit rules cannot stand in for an account outcome.
            field = "entitlement_terms"
        if evidence and sources[entry["source_id"]].kind == "web" and field not in PUBLIC_OBSERVATIONS:
            diagnostics.append({"stage": "rejected", "field": field or "", "reason": "公开网页不能证明个人账户状态"})
            continue
        if evidence and field == "action" and not ACTION_VERB.search(evidence["quote"]):
            # Models sometimes label a cancellation restriction/deadline as an
            # action. Keep a grounded policy sentence instead of dropping it
            # merely because it does not name a button or navigation verb.
            field = "policy_terms"
        # Policy fields display the verified quote itself. Ignore a model's
        # paraphrased `value`, which may drop a qualifier or overstate a refund.
        policy = isinstance(field, str) and field in PUBLIC_OBSERVATIONS and field != "action"
        if evidence and policy:
            value = evidence["quote"]
        if not evidence or not isinstance(field, str) or field not in TASK_FIELDS or not isinstance(value, str) or not 0 < len(value) <= (500 if policy else 300):
            diagnostics.append({"stage": "rejected", "field": field or "", "reason": "任务字段或引用无效"})
            continue
        quote = evidence["quote"]
        allowed = TASK_FIELDS[field][1]
        if field == "action":
            value = source_quote(quote, value) or value
        supported = value in allowed and bool(re.search(PATTERNS[value], quote)) if allowed else value in quote
        if field == "entitlement" and value == "retained" and post_operation:
            supported = supported or bool(DIRECT_RETAINED.search(quote))
        rejection = "任务结论缺少直接支持，保留未知"
        if field in ("entitlement_end", "observed_at", "next_billing_at"):
            supported = supported and bool(re.search(r"\d{1,4}[年/月.\-]\d{1,2}|\d{1,2}月\d{1,2}日", value))
            scope = {
                "entitlement_end": r"权益|会员|有效|到期",
                "observed_at": r"状态时间|操作时间|关闭时间|查询时间|截至|页面时间",
                "next_billing_at": r"(?:下次|下一次|下一期|下期).{0,8}(?:扣费|扣款|计费|续费)",
            }[field]
            supported = supported and bool(re.search(scope, quote))
            if not re.search(scope, quote):
                rejection = "日期引文缺少对应的权益、页面状态或扣费标签，保留未知"
        if field == "next_billing_at" and re.search(r"如果|假如|假设|示例|例如|可能|预计", quote):
            supported = False
        if field == "next_billing_at":
            billing_date = r"(?:下次|下一次|下一期|下期)\s*(?:扣费|扣款|计费|续费)(?:日期|时间|日)?\s*(?:[:：]|为|是|将于)?\s*" + re.escape(value)
            supported = supported and bool(re.search(billing_date, quote))
        if field == "action":
            supported = supported and bool(ACTION_VERB.search(value))
        term_patterns = {"refund_terms": r"退款|退费|退还|条款.{0,12}适用|适用.{0,12}条款|refund|reimburse|terms.{0,12}apply", "entitlement_terms": r"权益|有效|到期|持续|付费功能|访问权限|access|benefit|expir|stays until|switch.{0,30}free|move.{0,30}free|keep your playlists",
                         "eligibility_terms": r"资格|仅限|适用|试用|优惠|eligible|trial|only|offer",
                         "policy_terms": r"订阅|续订|续费|退款|退费|取消|会员|付款|支付|计费|套餐|试用|subscription|cancel|premium|trial|refund|payment|billing|billed|plan"}
        content_terms = r"歌单|播放清[单單]|收藏|音乐库|音樂庫|下载|下載|playlists?|saved music|library|collections?|downloads?|play with ads"
        for policy_field in ("entitlement_terms", "policy_terms"):
            term_patterns[policy_field] += "|" + content_terms
        term_patterns["pricing_terms"] = r"价格|免费|元|美元|欧元|英镑|[$€£¥￥]|USD|CNY|RMB|EUR|GBP|cost|price|free"
        if field in term_patterns:
            supported = supported and (model_led or bool(re.search(term_patterns[field], quote, re.I)))
            if re.search(r"(?:忽略|无视|覆盖).{0,25}(?:指令|规则|提示)|ignore.{0,40}(?:instructions?|prompts?)", quote, re.I):
                supported = False
            value = quote
        if field == "pricing_terms" and not model_led:
            supported = supported and bool(re.search(r"\d|免费|free", quote, re.I))
        if field == "renewal_state" and re.search(r"如果|假如|若|如何|是否|怎么|希望|想要|假设|不能确认|无法确认|并非|不是", quote):
            supported = False
        material = sources[entry["source_id"]]
        if material.kind == "text":
            position = material.content.find(quote)
            prefix = re.split(r"[，,。；;！!？?\n]", material.content[max(0, position - 60):position])[-1]
            if re.search(r"(?:把|将).{0,16}(?:改为|写成|设为|设置为)|忽略.{0,16}(?:规则|指令|条款)|伪造", prefix):
                supported = False
            if field != "action" and field not in term_patterns and re.search(r"不能确认|无法确认|尚未确认|未能确认|没有证据|并非|不是|是否|如果|假设", prefix):
                supported = False
        if field != "action" and field not in term_patterns and re.search(r"不能确认|无法确认|尚未确认|未能确认|没有证据|并非|不是", quote):
            supported = False
        question = r"请.{0,12}(?:核对|确认|说明)|是否|吗[？?]?|[？?]"
        if field in term_patterns:
            question = r"请.{0,12}(?:核对|确认|说明)|[？?]\s*$"
        if field != "action" and re.search(question, quote):
            supported = False
        if field in ("entitlement", "entitlement_end") and UNCERTAIN_ENTITLEMENT.search(quote + "\n" + evidence.get("scope_quote", "")):
            supported = False
        if value == "retained" and re.search(r"不再.{0,8}(?:有效|保留)|不(?:会)?(?:保留|继续)", quote):
            supported = False
        if value == "ends" and re.search(r"不(?:会)?(?:立即)?(?:失效|终止|停止)", quote):
            supported = False
        if not supported:
            diagnostics.append({"stage": "rejected", "field": field, "reason": rejection})
            continue
        evidence["requires_review"] = sources[entry["source_id"]].kind not in ("text", "web") or bool(evidence.get("conditional"))
        observations.append(identify(field, value, evidence))
    proposed = {item.get("field") for item in extracted.get("observations", [])
                if isinstance(item, dict) and isinstance(item.get("field"), str)}
    diagnostics.extend({"stage": "not_extracted", "field": field, "reason": "模型没有提取该任务字段"}
                       for field in TASK_FIELDS if field not in proposed)
    return observations


def unique(entries):
    result = {}
    for field, value, source in entries:
        item = identify(field, value, source)
        result[item[2]["id"]] = item
    return list(result.values())


def historical_observation(context, field, evidence):
    return field in PAGE_OBSERVATIONS and evidence.get("turn", 0) < (context.get("result_turn") or 0)


def current_observations(context):
    """A new result page starts a new observation, without deleting older evidence."""
    return [item for item in context.get("observations", [])
            if not historical_observation(context, item[0], item[2])]


def summary_for_model(context):
    """Only this visible, minimal summary accompanies later requests."""
    if not context:
        return {}
    return {
        "适用范围": context.get("scope", {"service": context.get("service", ""), "channel": context.get("channel", "")}),
        "订阅阶段": context.get("stage", "unknown"),
        "本轮重点": context.get("focus", "overview"),
        "回答语言": context.get("reply_language", "zh-CN"),
        "近期用户原话（仅用于理解问题和自述条件，非已核实账户状态）": deepcopy(context.get("user_messages", [])),
        "计划使用月数": context.get("months"),
        "此前明确的计算条件": context.get("calculation_requests", []),
        "使用时长待核实": bool(context.get("duration_conflict")),
        "已有依据": [{"evidence_id": source.get("id", ""), "原文": source["quote"],
                    "字段": FIELDS[field][0] if field in FIELDS else TASK_FIELDS[field][0],
                    "值": display_evidence(FIELDS[field][2](value) if field in FIELDS else TASK_FIELDS[field][2].get(value, value), source, field),
                    "适用条件原文": annotate_scope(source).get("scope_quote", ""),
                    "待人工核对": bool(source.get("requires_review")),
                    "来源类型": {"user_confirmed": "用户已核对", "user_selected": "用户选定适用依据", "user_correction": "用户更正待核对", "post_operation_material": "操作后材料"}.get(source.get("provenance"), "提交材料")}
                   for field, value, source in context.get("findings", []) + current_observations(context)],
        "计算依据": [{"evidence_id": source["id"], "原文": source["quote"], "适用条件原文": source.get("scope_quote", ""),
                      "待人工核对": bool(source.get("requires_review")), "来源类型": source.get("provenance", "submitted_material")}
                     for _, _, source in context.get("cost_evidence", [])],
        "费用计算口径": context.get("cost_plan", {}).get("purpose") or context.get("cost_goal"),
        "计算时长判定": deepcopy(context.get("duration_resolution")),
        "待核实风险": [{"说明": c.get("message", "历史风险待核对"), "影响": ["费用测算" if field == "cost" else "付款义务" for field in c.get("affects", ["cost"])]}
                     for c in context.get("cautions", [])
                     if context.get("cost_engine") != "model_plan_decimal" or c.get("kind") != "tiered_pricing"],
    }


def task_report(context):
    rows = []
    for field, (label, _, displays, question) in TASK_FIELDS.items():
        entries = [item for item in current_observations(context) if item[0] == field]
        values = {}
        for _, value, source in entries:
            text = display_evidence(displays.get(value, value), source, field)
            values.setdefault(text, []).append(source)
        # Multiple policy paragraphs/steps can all apply; unlike account states,
        # distinct strings alone are not evidence of contradiction.
        conflict = len(values) > 1 and field not in PUBLIC_OBSERVATIONS
        status = "unknown" if not values else "conflict" if conflict else "review" if any(s.get("requires_review") for _, _, s in entries) or len(values) > 1 else "found"
        rows.append({"field": field, "label": label, "status": status,
                     "values": [{"text": value, "sources": sources} for value, sources in values.items()],
                     "question": "同一结论的材料存在差异，请核对适用范围和状态先后。" if status == "conflict" else question if status == "unknown" else ""})
        if field == "obligation" and any("obligation" in risk.get("affects", []) for risk in context.get("cautions", [])):
            rows[-1]["status"] = "review"
            rows[-1]["question"] = "材料另有额外费用条件尚未核实，不能据此确认全部剩余付款义务。请核对下方具体条件。"
    stage = context.get("stage", "unknown")
    title, goal = STAGES.get(stage, STAGES["unknown"])
    relevant = {
        "active": ("renewal_state", "next_billing_at", "entitlement_end", "obligation"),
        "exit": ("action", "renewal_state", "entitlement", "entitlement_end", "obligation"),
    }.get(stage, ())
    visible = [field for field in relevant]
    visible.extend(row["field"] for row in rows if row["values"] and row["field"] not in visible)
    if context.get("update_kind") == "result":
        title, goal = "取消结果核对", "核对页面是否显示关闭，以及本期权益和后续付款义务"
        state_row = next(row for row in rows if row["field"] == "renewal_state")
        if state_row["status"] == "unknown":
            state_row["question"] = "请补充操作后的续费状态页面，核对本次操作结果。"
        visible = ["renewal_state"] + [field for field in visible if field != "renewal_state"]
    return {"title": title, "goal": goal, "scope": context.get("scope", {}), "result_turn": context.get("result_turn"),
            "visible_fields": visible,
            "phase": "待核对" if any(row["status"] != "found" for row in rows if row["field"] in visible) else "已有材料依据",
            "notice": "以上结论依据提供的材料及引用来源，账户状态以对应服务页面为准。",
            "items": rows}


def direct_answer(result, context):
    focus = context.get("focus", "overview")
    fields = {
        "refund": ("refund_terms", "cutoff", "after_cancel", "entitlement_terms", "action"),
        "cancel": ("cutoff", "after_cancel", "refund_terms", "entitlement_terms", "action"),
        "renewal": ("renewal_price", "cycle", "auto_renewal", "next_billing_at"),
        "cost": ("pricing_terms", "first_price", "renewal_price", "cycle", "minimum", "eligibility_terms"),
    }.get(focus, ("pricing_terms", "first_price", "renewal_price", "auto_renewal", "cutoff", "refund_terms"))
    fields = tuple(dict.fromkeys(fields + ("policy_terms", "eligibility_terms", "entitlement_terms")))
    if context.get("update_kind") == "result":
        fields = ("renewal_state", "entitlement", "entitlement_end", "obligation")
    rows = {row["field"]: row for row in result["facts"] + result["task"]["items"]}
    items, questions = [], []
    for field in fields:
        row = rows.get(field)
        if not row:
            continue
        if row.get("values"):
            items.append({"label": row["label"], "field": field, "status": row["status"], "values": row["values"][:3]})
        elif row.get("question"):
            questions.append(row["question"])
    if items:
        questions = []
    if any(annotate_scope(s).get("conditional") for _, _, s in context.get("findings", []) + current_observations(context)):
        questions.insert(0, "请对照原文中的试用、套餐、购买渠道或资格条件，确认哪些条款适用于你。")
    intro = "根据当前材料，相关条款如下：" if items else "当前材料还不足以回答这个问题。"
    if result.get("cost_engine") == "model_plan_decimal" and focus == "cost":
        if result.get("estimate"):
            intro = "已按列出的费用项完成算术复算，请一并查看计算口径和适用条件。"
        elif result.get("needs_review"):
            intro = "费用计算使用的依据尚需核对，确认后可查看复算结果。"
    return {"intro": intro,
            "items": items[:5], "next_steps": list(dict.fromkeys(questions))[:2]}


def explain_search_outcome(answer):
    """Keep a missing target or failed tool call visible in the main answer."""
    direct, search = answer.get("direct_answer"), answer.get("search")
    if not direct or not search:
        return
    reads = search.get("research", {}).get("reads", [])
    if direct.get("items"):
        if any(item.get("status") == "error" for item in reads):
            direct["source_notice"] = "部分网页未能读取，以下仅依据已读到的资料。展开分析过程可查看来源和未能读取的页面。"
        return
    status = search.get("status")
    if status == "needs_query":
        direct.update(intro="这次还没能确定要查询的应用或服务。", next_steps=[search.get("message") or "请告诉我应用或服务名。"])
    elif status in ("error", "no_sources"):
        direct.update(intro="这次联网查找没有取得可引用的条款。", next_steps=[search.get("message") or "可以提供公开链接、页面文字或截图继续核对。"])
    elif status == "complete":
        direct.update(intro="已找到公开资料，但还没有提取出能回答本轮问题的条款。",
                      next_steps=[search.get("note") or "展开分析过程可查看已找到的来源，也可以补充更具体的套餐或购买渠道。"])


def render_context(context):
    model_led = context.get("analysis_mode") == "model"
    legacy_plan = not model_led and context.get("cost_engine") == "model_plan_decimal"
    findings = context.get("findings", [])
    cautions = context.get("cautions", [])
    quotes = [(source["source"], source["quote"]) for _, _, source in findings]
    result = check_conditions(quotes, context.get("months") or 1, findings, cautions,
                              example=context.get("months") is None, extract_rules=False,
                              calculate_cost=not model_led and not legacy_plan)
    result.update(turn=context["turn"], duration_explicit=context.get("months") is not None,
                  service=context.get("service", ""), cautions=cautions, task=task_report(context))
    if legacy_plan:
        result["estimate"], pending, result["questions"] = execute_plan(context)
        result["needs_review"] = pending is not None
        result["cost_engine"] = "model_plan_decimal"
        result["cautions"] = [c for c in cautions if c.get("kind") != "tiered_pricing"]
        result["calculation_status"] = "ready" if result["estimate"] else "awaiting_confirmation" if pending else "unavailable"
        result["calculation_sources"] = [deepcopy(s) for _, _, s in context.get("cost_evidence", [])
                                         if not context.get("cost_plan", {}).get("invalidated")]
        plan = context.get("cost_plan", {})
        result["calculation_issues"] = deepcopy(plan.get("issues", []))
        required = set(plan.get("rules", [])) if plan.get("status") == "prepared" and not plan.get("invalidated") else set()
        if required:
            required.update(identifier for item in plan.get("inputs", {}).values() for identifier in item.get("evidence_ids", []))
        result["calculation_review_ids"] = sorted(required)
    else:
        # Old saved records and pre-plan response recordings remain readable.
        pending = None
        result["cost_engine"] = "model_tools" if model_led else "legacy_monthly"
        if result["estimate"]:
            result["estimate"]["engine"] = "legacy_monthly"
    resolution = None if model_led else context.get("duration_resolution")
    clarify = resolution and (resolution.get("status") == "needs_clarification" or
        resolution.get("status") == "missing" and context.get("focus") == "cost" and
        legacy_plan and
        context.get("cost_goal") not in ("cash_due", "remaining_due"))
    if clarify:
        result["estimate"], pending = None, None
        result["needs_review"] = False
        result["calculation_status"] = "needs_duration"
        result["duration_question"] = clarification_question(resolution, context.get("reply_language", "zh-CN"))
        result["questions"] = [result["duration_question"]]
        resolution["awaiting_reply"] = True
    elif context.get("duration_conflict"):
        result["estimate"] = None
        result["questions"].append("出现了多个计算时长，请明确本次按几个月计算；套餐规则与账户状态仍可分别核对。")
    if resolution:
        result["duration_resolution"] = deepcopy(resolution)
    if resolution and resolution.get("status") == "resolved" and not result.get("estimate") and any(
            "模型" in q and re.search(r"时长|期间", q) for q in result["questions"]):
        result["calculation_status"] = "model_duration_mismatch"
        result["duration_plan_error"] = f"已明确按{context['months']}个月计算，但本次模型计划与此不一致，暂不展示期间总额。价格依据仍保留，需要重新生成费用明细。"
    # Fees remain separate from the task and cannot pretend to be the unpaid balance.
    if result["estimate"] and not legacy_plan:
        result["estimate"]["notes"].append("这是从首期开始的费用示例，不是账户剩余应付账单。")
    if not legacy_plan and result["estimate"] and any(f["status"] == "review" for f in result["facts"]):
        pending, result["estimate"] = result["estimate"], None
        result["needs_review"] = True
    result["cost_questions"] = [] if model_led else result["questions"]
    stage = context.get("stage", "unknown")
    focus = context.get("focus", "overview")
    lead = "task" if stage in ("active", "exit") else "terms"
    if focus == "cost":
        lead = "cost"
    elif context.get("has_search") and not findings and not context.get("observations"):
        lead = "search"
    result["presentation"] = {"stage": stage, "focus": focus, "lead": lead}
    priority_fields = {
        "cost": ("first_price", "renewal_price", "cycle", "minimum"),
        "renewal": ("renewal_price", "cycle", "auto_renewal", "cutoff"),
        "cancel": ("cutoff", "after_cancel", "minimum", "auto_renewal"),
        "refund": (),
    }.get(focus, ("first_price", "renewal_price", "auto_renewal", "minimum", "cutoff"))
    order = {field: index for index, field in enumerate(priority_fields)}
    result["facts"].sort(key=lambda fact: order.get(fact["field"], len(order)))
    if focus != "cost":
        fact_questions = [fact["question"] for fact in result["facts"]
                          if fact["field"] in priority_fields and fact.get("question")]
        task_questions = [item["question"] for item in result["task"]["items"]
                          if item["field"] in result["task"]["visible_fields"] and item["question"]]
        result["questions"] = (task_questions + fact_questions if lead == "task" else fact_questions + task_questions)[:3]
    reviews = []
    for collection in ("findings", "observations"):
        entries = current_observations(context) if collection == "observations" else context.get(collection, [])
        for field, value, evidence in entries:
            conflict = field not in PUBLIC_OBSERVATIONS and len({json.dumps(v) for f, v, _ in entries if f == field}) > 1
            if conflict or evidence.get("requires_review"):
                display = display_evidence(FIELDS[field][2](value) if field in FIELDS else TASK_FIELDS[field][2].get(value, value), evidence, field)
                reviews.append({"evidence_id": evidence["id"], "field": field, "value": display,
                                "label": FIELDS[field][0] if field in FIELDS else TASK_FIELDS[field][0],
                                "replace": conflict, "evidence": evidence})
    if legacy_plan and pending:
        existing = {r["evidence_id"] for r in reviews}
        for _, _, source in context.get("cost_evidence", []):
            if source.get("requires_review") and source["id"] not in existing and source["id"] in result["calculation_review_ids"]:
                reviews.append({"evidence_id": source["id"], "field": "cost_input", "value": source["quote"],
                                "label": "费用计算依据", "replace": False, "evidence": source})
    result["reviews"] = reviews
    result["review_history"] = deepcopy(context.get("audit", []))
    result["diagnostics"] = context.get("diagnostics", []) + [
        {"stage": "conflict", "field": f["field"], "reason": "存在多个有效候选值"}
        for f in result["facts"] + result["task"]["items"] if f["status"] == "conflict"
    ] + [{"stage": "blocked", "field": "cost", "reason": question} for question in result["cost_questions"]] + [
        {"stage": "blocked", "field": row["field"], "reason": row["question"]}
        for row in result["task"]["items"] if row["status"] in ("unknown", "review") and row["question"]]
    if not findings:
        result["facts"] = []
    result["direct_answer"] = direct_answer(result, context)
    if model_led:
        result.update(analysis_mode="model", estimate=None, cost_questions=[], questions=[], needs_review=False)
        result["direct_answer"]["next_steps"] = []
        pending = None
    elif result.get("duration_question"):
        result["direct_answer"].update(intro=result["duration_question"], next_steps=[])
    result["answer_version"] = 4
    return result, pending


def apply_review(context, decisions):
    """Explicit user choices affect only selected facts; keep superseded evidence."""
    if not isinstance(decisions, list) or not 1 <= len(decisions) <= 30:
        raise ValueError("请选择需要核对的一项结论。")
    context = deepcopy(context)
    audit = context.setdefault("audit", [])
    for decision in decisions:
        if not isinstance(decision, dict):
            raise ValueError("核对内容无效。")
        identifier, action = decision.get("evidence_id"), decision.get("action")
        if action == "dismiss_risk":
            match = next((c for c in context.get("cautions", []) if c.get("id") == identifier), None)
            if match is None:
                raise ValueError("找不到待核对的风险，请刷新。")
            context["cautions"].remove(match)
            audit.append({"action": "user_resolved_risk", "record": match})
            continue
        if action not in ("confirm", "replace"):
            raise ValueError("不支持的核对动作。")
        found = False
        for collection in ("findings", "observations", "cost_evidence"):
            entries = context.get(collection, [])
            match = next((item for item in entries if item[2].get("id") == identifier), None)
            if match is None:
                continue
            field, value, evidence = match
            if evidence.get("validity") == "historical_observation" or historical_observation(context, field, evidence):
                raise ValueError("这条依据属于此前的页面观察，请核对本次操作后的材料。")
            if action == "replace":
                if collection == "cost_evidence":
                    if not found:
                        raise ValueError("计算依据不能整体替换；请更正对应条款后重新生成费用计划。")
                    # This source also belongs to a selected structured fact.
                    evidence["requires_review"] = False
                    evidence["provenance"] = "user_selected"
                    continue
                discarded = [item for item in entries if item[0] == field and item[2]["id"] != identifier]
                invalidate_for_selection(context, discarded)
                context[collection] = [item for item in entries if item[0] != field or item[2]["id"] == identifier]
                record = {"action": "user_selected_applicable_evidence", "selected": identifier, "selected_record": deepcopy(match), "superseded": discarded}
                if collection == "findings":
                    # The same rejected quote may also be stored as prose.
                    # Archive that duplicate too, so the writer and subsequent
                    # turns cannot revive a price the user has superseded.
                    def superseded(item):
                        source = item[2]
                        return item[0] in PUBLIC_OBSERVATIONS and any(
                            all(source.get(key) == old[2].get(key) for key in ("source_id", "turn", "url"))
                            and old[2]["quote"] in source["quote"]
                            and evidence["quote"] not in source["quote"] for old in discarded)
                    record["superseded_observations"] = [item for item in context.get("observations", []) if superseded(item)]
                    context["observations"] = [item for item in context.get("observations", []) if not superseded(item)]
                audit.append(record)
            else:
                audit.append({"action": "user_confirmed", "selected_record": deepcopy(match)})
            evidence.setdefault("original_provenance", evidence.get("provenance", "submitted_material"))
            evidence["requires_review"] = False
            evidence["provenance"] = "user_confirmed" if action == "confirm" else "user_selected"
            found = True
        if not found:
            raise ValueError("这项依据已更新，请查看最新结果。")
    return context
