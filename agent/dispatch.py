"""Validate the whole group before executing any requests or prompting for consent."""
import web_tools

from .budget import BudgetExceeded, MAX_TOKENS
from .evidence import EvidenceError, compact
from .permissions import Denied
from .tools import FINAL, QUESTIONS, WEB, Invalid, decode

INVALID = (KeyError, ValueError, TypeError, IndexError, AttributeError, RecursionError, ArithmeticError)


def _failure(error):
    code = getattr(error, "code", "invalid_input")
    if isinstance(error, web_tools.WebToolError):
        return {"error": "无法读取，不能视为没有相关政策。", "code": getattr(error, "code", "transport_failed"), "next": "use_evidence"}
    hint = str(error) if isinstance(error, (Denied, EvidenceError)) else "请核对原文、单位和输入依据。"
    result = {"rejected": hint, "code": code, "next": "revise_args"}
    if code in ("approval_refused", "approval_unavailable", "extension_refused", "approval_timeout",
                "recipient_denied", "repeated_query", "repeated_link", "repeated_action", "limit", "budget_exhausted"):
        result["next"] = "use_evidence"
    if getattr(error, "path", None):
        result["path"] = error.path
    if isinstance(error, EvidenceError) and getattr(error, "errors", None):
        result["errors"] = error.errors
    if hasattr(error, "candidates"):
        result.update(ok=False, reason=hint, candidates=error.candidates)
    if isinstance(error, Invalid) and error.allowed:
        result["allowed"] = error.allowed
    return result


def _preflight(turn, calls):
    prepared, blocked, seen = {}, {}, set()
    tools, journal = turn.tools, turn.journal
    access = tools.access
    counts = dict(access.counts)
    if tools.task is not None:
        tools.task.begin()
    for i, call in enumerate(calls):
        turn.guard()
        journal.select(i, call["function"]["name"])
        journal.emit("proposed", arguments=call["function"]["arguments"])
        try:
            name, args = tools.parse(call["function"], first=i == 0)
            journal.emit("parsed", parsed=args)
            if name == "calculate_plan" and len(calls) > 1:
                raise Invalid("mixed_plan", message="本批均未执行。下一次只发 calculate_plan，不要同时查规范或提交答案。")
            if name in FINAL and len(calls) > 1:
                raise Invalid("mixed_terminal", message="收尾动作需与调查分开，单独提交。")
            sig = tools.preflight(name, args)
            if sig in seen or (sig in tools.seen and name != "list_evidence"):
                raise Invalid("repeated_action", message="请复用已有结果。")
            seen.add(sig)
            if name in WEB:
                counts["read" if name == "read_webpage" else "search"] += 1
                counts["http"] += access.http_cost(name)
                if counts["search"] > 2 or counts["read"] > 4 or counts["http"] > 12:
                    raise Invalid("limit", message="本批动作超过剩余联网额度。")
            prepared[i] = (name, args, sig)
            journal.emit("preflight")
        except INVALID as exc:
            blocked[i] = _failure(exc)
            if blocked[i]["code"] == "stale_reference" and blocked[i].get("path") == "id":
                blocked[i].update(allowed=list(turn.ledger.records),
                                  rejected="请选用本轮已有的 E 编号。同一材料可重复引用，用不同的原文片段区分收费项。")
            if blocked[i]["code"] in ("ambiguous_correction", "duration_missing"):
                blocked[i].update(next="ask_user" if "ask_user" in tools.specs else "submit_answer",
                                  field="correction" if blocked[i]["code"] == "ambiguous_correction" else "duration")
            if blocked[i]["code"] == "plan_limit":
                blocked[i].update(next="use_evidence")
            journal.emit("preflight", status="blocked", code=blocked[i]["code"],
                         path=blocked[i].get("path"), next=blocked[i]["next"])
    if tools.task is not None and not blocked:
        tools.task.accept()
    return prepared, blocked


def _validate_group(calls):
    if not isinstance(calls, list) or not 1 <= len(calls) <= 10:
        raise ValueError
    ids = set()
    for call in calls:
        fn = call["function"]
        identifier = call["id"]
        if (not isinstance(identifier, str) or not identifier.strip() or identifier in ids or
                call["type"] != "function" or not isinstance(fn["name"], str) or not fn["name"] or
                not isinstance(fn["arguments"], str)):
            raise ValueError
        ids.add(identifier)


def dispatch(turn, msg):
    calls = msg.get("tool_calls")
    journal, tools, budget = turn.journal, turn.tools, turn.budget
    # Preserve native continuation fields only in the private provider history.
    turn.messages.append(msg)
    if calls is None:
        journal.emit("direct_draft")
        return decode(msg["content"]), None
    journal.batch += 1
    try:
        _validate_group(calls)
    except INVALID:
        journal.emit("protocol", status="stopped", code="invalid_group")
        turn.diagnostics.append("invalid_group")
        raise
    if budget.total_tokens >= MAX_TOKENS or not budget.remaining():
        raise BudgetExceeded
    prepared, blocked = _preflight(turn, calls)
    plan_retry = None
    if blocked and tools.billing:
        # One failed group costs one request, even if it contains multiple proposals.
        failed = [i for i in blocked if calls[i]["function"]["name"] == "calculate_plan"]
        if failed:
            first = blocked[failed[0]]
            plan_retry = tools.plan_feedback(first)
            for i in failed[1:]:
                blocked[i]["next"] = first["next"]
    advanced = False
    terminal = (None, None)
    for i, call in enumerate(calls):
        turn.guard()
        name = call["function"]["name"]
        journal.select(i, name)
        previous = turn.ledger.version
        status, code = "ok", None
        if blocked:
            obs = blocked.get(i, {"code": "batch_skipped", "rejected": "同批预检未通过，本项未执行。",
                                  "next": "revise_args"})
            code = obs["code"]
            status = "blocked" if i in blocked else "skipped"
        else:
            name, args, signature = prepared[i]
            if name in FINAL:
                terminal = (args, None) if name == "submit_answer" else (None, QUESTIONS[args["field"]])
                obs = {"received": True}
            else:
                try:
                    reserve = {"review_messages": turn.review_reserve()} if tools.task is not None else {}
                    if (not budget.can_finish(turn.messages, **reserve)
                            or budget.investigation_remaining() <= 0):
                        tools.stale = 2
                        raise Denied("保留收尾额度。", "budget_exhausted")
                    if name == "list_evidence":
                        # Earlier siblings may have inserted evidence.
                        signature = tools.preflight(name, args)
                    cached = signature in tools.seen
                    journal.emit("execute", cached=cached, inputs=args)
                    obs = tools.execute(name, args, signature)
                    turn.guard()
                    if name == "calculate_plan":
                        # Never retain an approved line after replacing the underlying plan.
                        turn.claims = [c for c in turn.claims if not c.get("calculation", {}).get("billing")]
                        if obs.get("normalized"):
                            journal.emit("plan_normalized", adjustments=obs["normalized"])
                        direct = args.get("output") == "fees_only"
                        if obs.get("check_coverage") and tools.task is None:
                            # Preserve the original subtotal until a separately sourced replacement is accepted.
                            suggestion = {
                                **obs,
                                "next": "当前仅支持小计。请核对 check_coverage 列出的原件。单项减免只说明该项的适用性。"
                                        "如有适用的完整范围声明，请逐字绑定 coverage_refs 后重提一次方案。"
                                        "否则用当前 plan_id 送审，不得擅自补全。",
                            }
                            history = [*turn.messages, {"role": "tool", "tool_call_id": call["id"],
                                                        "content": compact(suggestion)}]
                            if budget.can_investigate(history, tools.definitions()):
                                obs = suggestion
                                direct = False
                                journal.emit("check_coverage")
                        if direct:
                            # Same version check and full independent audit as an explicit submit_answer.
                            terminal = ({"plan_id": obs["plan_id"]}, None)
                            journal.emit("plan_to_review")
                    if previous != turn.ledger.version:
                        journal.emit("evidence", ledger_before=previous)
                        if turn.review_version is not None:
                            turn.claims, turn.gaps = [], []
                    if name in ("search_web", "request_search"):
                        if not obs["candidates"]:
                            status, code = "empty", "no_candidates"
                    elif name == "read_webpage" and not obs["document"]:
                        status, code = "empty", "empty_document"
                    if status == "empty":
                        obs.update(code=code, next="use_evidence",
                                   note="本次未取得可引用正文，可尝试其他已授权线索。")
                    if not cached and status == "ok" and name != "inspect_image":
                        if name == "read_webpage":
                            advanced |= turn.ledger.version != previous
                        elif name in ("read_evidence", "read_document"):
                            advanced |= bool(obs.get("text"))
                        else:
                            advanced = True
                except (web_tools.WebToolError, *INVALID) as exc:
                    obs = _failure(exc)
                    code = obs["code"]
                    status = "failed" if code == "transport_failed" else "empty" if code == "empty_document" else "blocked"
        if status == "empty":
            turn.diagnostics.append(code)
        if status in ("failed", "blocked"):
            if code == "transport_failed":
                turn.diagnostics.append("web_unavailable")
            else:
                turn.diagnostics.extend(["tool_denied", "denied_" + code])
                if code == "approval_refused":
                    turn.diagnostics.append("denied_extension_refused")
        journal.emit("finish", status=status, code=code, ledger_before=previous, observation=obs,
                     recoverable=status in ("blocked", "empty", "failed") and
                     code not in ("limit", "budget_exhausted") and budget.can_investigate(turn.messages))
        turn.messages.append({"role": "tool", "tool_call_id": call["id"], "content": compact(obs)})
    journal.select(None, "")
    tools.stale = 0 if advanced else tools.stale + 1
    if plan_retry is not None:
        # Different first-time errors may be repaired within the original
        # request/time/token ceiling. A repeated error forces a final draft.
        tools.stale = 0 if plan_retry else 2
    return terminal
