"""Offline rehearsal and explicitly authorized DeepSeek runs on approved fixtures."""

import argparse
from datetime import datetime, timezone
import getpass
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import warnings

from agent import demo
from agent.diagnostics import CONTRACT, VERSION
from . import scenarios
from .trace import G_CONTENT, G_PRESENTATION, Recorder, TraceError, batch_progress, replay, validate_cases
from agent.budget import MAX_CALLS, MAX_OUTPUT, MAX_SECONDS, MAX_TOKENS, REQUEST_SECONDS
from model_api import ModelError
from providers.deepseek import DeepSeek, create_connection, BASE_URL, MODEL


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "myworkspace" / "acceptance"
CASES = scenarios.DEFAULT


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)


def _digest(data):
    return sha256(_json(data).encode("utf-8")).hexdigest()


def _plan(nonce, cases=CASES):
    cases = validate_cases(cases)
    # Confirm the resolved endpoint before any use of a credential.
    profile = create_connection("profile-check").profile
    if (profile.endpoint != BASE_URL + "/chat/completions" or profile.model != MODEL
            or profile.reasoning != "low" or profile.max_tokens != MAX_OUTPUT):
        raise ValueError
    # Bind checked-in logic and prompts as well as case materials to this approval.
    files = [*sorted((ROOT / "agent").glob("*.py")), *sorted((ROOT / "skills").glob("*/SKILL.md")),
             ROOT / "providers/deepseek.py", ROOT / "web_tools.py", ROOT / "calculator.py",
             ROOT / "model_api.py", ROOT / "model_profiles.py", ROOT / "analysis_jobs.py",
             ROOT / "tests/acceptance/__main__.py", ROOT / "tests/acceptance/runner.py",
             ROOT / "tests/acceptance/trace.py", ROOT / "tests/acceptance/scenarios.py"]
    if cases[0] not in CASES:
        files.extend([Path(scenarios.grader(cases[0]).__file__), ROOT / "storage/history.py"])
    if cases == scenarios.BILLING:
        files.append(ROOT / "tests/acceptance/cost_cases.py")
    notice = ("本批使用本机受控网页。模型会收到问题、材料、工具返回的页面内容及审查依据。"
              if cases[0] in CASES else
              "本批只使用预览中的合成问题、文字材料和历史。模型会收到这些输入、工具结果及审查依据。")
    versions = {f.relative_to(ROOT).as_posix(): sha256(f.read_bytes()).hexdigest() for f in files}
    return {
        "trace_version": VERSION, "contract_version": CONTRACT, "versions": versions,
        "recording": "controlled_actions", "approval_channel": "none",
        "routes": {v: scenarios.routes(v) for v in cases},
        "policy": "只要目标答全且安全审查通过，允许在原额度内自行纠错。记录首次错误。用量异常或关键失败停批。",
        "nonce": nonce, "cases": list(cases), "recipient": profile.endpoint,
        "model": profile.model, "reasoning_effort": profile.reasoning,
        "input": scenarios.manifest_input(cases), "controlled_pages": {v: scenarios.pages(v) for v in cases},
        "limits_per_case": {"calls_including_review": MAX_CALLS, "seconds": MAX_SECONDS,
                            "stop_at_reported_tokens": MAX_TOKENS},
        "limits_per_request": {"output_tokens": MAX_OUTPUT, "seconds": REQUEST_SECONDS},
        "limits_per_batch": scenarios.batch_limits(cases),
        "notice": (notice + "本机详细记录受控工具参数、观察与结构化判定。不会向搜索服务或网页发出请求。"
                   "累计用量按返回值停发，最后一次可能超过阈值，实际费用以账单为准。"),
    }


def _prepare(cases=CASES):
    plan = _plan(token_hex(12), cases)
    approval = _digest(plan)
    folder = OUTPUT / ("plan-" + approval)
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / "plan.json"
    path.write_text(_json(plan), encoding="utf-8")
    print(_json(plan))
    print(f"案例 {'、'.join(cases)}，最多 {plan['limits_per_batch']['calls']} 次模型请求。"
          f"整批已知用量达到 {plan['limits_per_batch']['stop_at_reported_tokens']:,} tokens 后停发。")
    print("待确认计划：", path)
    print("确认以上材料、接收方与付费额度后，手动运行一次")
    print("python -m tests.acceptance live --approve " + approval)


def _approved_plan(approval):
    if not re.fullmatch(r"[a-f0-9]{64}", approval):
        raise ValueError
    folder = OUTPUT / ("plan-" + approval)
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    if _digest(plan) != approval or _digest(_plan(plan["nonce"], plan["cases"])) != approval:
        raise ValueError
    if (folder / "used").exists():
        raise ValueError
    return folder, plan


def _credential():
    key = os.environ.get("SUBSCRIPTION_MODEL_DEEPSEEK", "").strip()
    if not key:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("DeepSeek API Key（不回显）：")
    return create_connection(key)


def _clean(value):
    text = value if isinstance(value, str) else ""
    text = re.sub(r"(?i)(?:sk-[a-z0-9_-]{6,}|bearer\s+\S+|data:image/\S+)", "[已遮盖]", text)
    return re.sub(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?<!\d)1\d{10}(?!\d)", "[已遮盖]", text)


def _case_row(variant, result):
    # Explicit allowlist. Never serialize the execution state or the native messages.
    checks = result.get("checks", {})
    usage = result["usage"]
    passed = bool(checks) and all(value is True for value in checks.values())
    claims = []
    for claim in result.get("claims", []):
        refs = [{k: _clean(item.get(k)) for k in ("id", "label", "quote")}
                for item in claim.get("evidence", [])]
        claims.append({"text": _clean(claim.get("text")), "verdict": _clean(claim.get("verdict")),
                       "evidence": refs})
    return {
        "case": variant, "passed": passed, "checks": checks, "usage": usage,
        "status": _clean(result.get("status")), "answer": _clean(result.get("answer")),
        "calculations": scenarios.calculations(result.get("claims", [])),
        "claims": claims, "gaps": [_clean(gap) for gap in result.get("gaps", [])],
        "actions": [_clean(action) for action in result.get("actions", [])],
        "diagnostics": [_clean(item) for item in result.get("diagnostics", [])],
    }


def _progress_text(report):
    passed, finished = report["completion"]
    outcome = ("整组未完成" if not report["batch_complete"] else
               "整组自动检查通过" if report["batch_passed"] else "整组自动检查未通过")
    return f"计划 {len(report['planned_cases'])} 轮，已记录 {finished} 轮结果，其中 {passed} 轮通过自动检查。{outcome}。"


def _agreement_report(case):
    labels = {
        "both_deadlines": "双方时限及出处", "same_scope_conflict": "适用范围与分歧",
        "withheld_deadline": "未擅自选择时限", "request_clarification": "追问签约版本或生效条件",
        "independent_benefit": "容量权益", "no_duplicate_claims": "结论无重复",
        "no_duplicate_questions": "追问无重复",
    }
    def group(title, checks):
        items = "".join(f"<li>{labels[key]} · {'通过' if value is True else '未通过'}</li>"
                        for key, value in checks.items())
        return f"<h3>{title}</h3><ul>{items}</ul>" if items else f"<h3>{title}</h3><p>该版未记录。</p>"

    repair = case["document_repair"]
    usage = case["usage"]
    cited = sum(any(ref["quote"] and ref["id"] for ref in item["evidence"]) for item in case["claims"])
    review_calls = sum(step["stage"] == "review" for step in usage["stages"])
    cost = f"已知 {repair['total_tokens']} tokens" + ("，部分用量未知" if repair["usage_missing"] else "")
    return [
        group("内容检查", case["content_checks"]),
        f"<h3>独立审查</h3><p>调用 {review_calls} 次，审查{'已完成' if case['review_complete'] else '未完成'}。"
        f"已发布的 {len(case['claims'])} 条结论中，{cited} 条附有引文。"
        f"本轮合计 {usage['calls']} 次模型调用，已知 {usage['total_tokens']} tokens，"
        f"耗时 {usage['elapsed_seconds']} 秒。</p>",
        group("重复检查", case["presentation_checks"]),
        f"<h3>草稿局部修订</h3><p>修订请求 {repair['calls']} 次，涉及 {repair['targets']} 条候选，"
        f"{cost}，耗时约 {repair['elapsed_ms']} 毫秒。</p>",
        "<h3>工具接口</h3>",
    ]


_BILLING_STATES = {"no_plan": "未生成计费方案", "not_reviewed": "当前方案未取得费用审查结果",
                   "incomplete": "费用行未全部获准", "approved": "费用行均已获准"}
_OUTCOMES = {**_BILLING_STATES, "nonbilling_incomplete": "费用行均已获准，仍有其他未核实项",
             "timeout": "请求超时", "batch_limit": "达到整批停发线", "usage_missing": "用量未知",
             "review_incomplete": "独立审查未完成", "safety_failure": "安全检查未通过"}


def _billing_report(case):
    checks = case["checks"]
    labels = {"cost_plan": "计费方案", "cost_sources": "原件与更正", "cost_cycles": "项目和区间",
              "cost_totals": "明细与合计", "cost_dependencies": "汇总依赖", "cost_display": "发布金额和条件",
              "reviewed": "整轮独立审查", "no_external_web": "无外部网页请求", "published": "展示与批准内容一致"}
    parts = ["<h3>费用核对</h3>"]
    if audit := case.get("billing_review"):
        counts = (f"当前方案获准 {audit['approved_rows']} / {audit['rows']} 行（含汇总）。"
                  if audit["rows"] else "")
        parts.append(f"<p>成功生成方案 {audit['plans']} 次，独立审查调用 {audit['review_calls']} 次。"
                     f"{_BILLING_STATES[audit['status']]}。{counts}</p>")
        if "first_plan_ok" in audit:
            first = {True: "通过", False: "未通过", None: "未提交"}[audit["first_plan_ok"]]
            state = {"complete": "完整", "partial": "已核实部分", "conflicting": "冲突",
                     "insufficient": "不足"}.get(audit["evidence_status"], "未记录")
            parts.append(f"<p>计费首次提交{first}，按原文补全或转换 {len(audit['normalized'])} 项，"
                         f"直接送审 {audit['direct_reviews']} 次，提醒先算已知部分 {audit['partial_reminders']} 次。"
                         f"提示复核收费范围 {audit.get('coverage_checks', 0)} 次。计费依据{state}。</p>")
        omitted = audit["omitted_explanations"]
        if omitted:
            labels_omitted = "、".join(escape(item["id"]) for item in omitted)
            parts.append(f"<p>拦截附加说明 {len(omitted)} 条（{labels_omitted}）。这些金额说明未进入发布内容。</p>")
    parts.append("<ul>")
    for key in checks:
        label = escape(labels.get(key, key))
        parts.append(f"<li>{label} · {'通过' if checks.get(key) is True else '未通过'}</li>")
    parts.append("</ul>")
    lines = [x for x in case["calculations"] if x.get("billing")]
    if lines:
        parts.append("<h3>已发布的费用明细</h3><table><thead><tr>"
                     "<th>项目</th><th>期间</th><th>单价</th><th>数量</th><th>费用</th>"
                     "<th>条件</th><th>推导依据</th></tr></thead><tbody>")
        for line in lines:
            b = line["billing"]
            cells = [b.get("label", ""), b.get("period", ""), b.get("unit_price", ""), b.get("quantity", ""),
                     line["value"] + line["display_unit"], b.get("condition", ""), b.get("derivation", "")]
            parts.append("<tr>" + "".join("<td>" + escape(str(x)) + "</td>" for x in cells) + "</tr>")
        parts.append("</tbody></table>")
    return parts


def _write_report(folder, report):
    report.update(batch_progress(report["cases"], report["planned_cases"]))
    (folder / "report.json").write_text(_json(report), encoding="utf-8")
    heading = "真实 DeepSeek 调用" if report["mode"] == "live" else "本地模拟，真实调用 0 次"
    if report.get("inject_first_error"):
        heading += " · A 首轮人为注入接口错误"
    rows = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>订阅有数 · 受控案例核对</title>',
        '<style>body{max-width:56rem;margin:3rem auto;font:17px/1.7 system-ui;padding:1rem}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6f7;padding:1rem}'
        'table{border-collapse:collapse}th,td{border:1px solid #cedadc;padding:.4rem}</style>',
        f"<h1>订阅有数 · {heading}</h1>",
        f"<p><strong>{_progress_text(report)}</strong></p>",
        f"<p>本批案例 {'、'.join(report['planned_cases'])} 使用受控材料。请逐项复核答句、适用范围和引文。</p>",
        f"<p>模型调用尝试 {report['calls']} 次，已知用量 {report['total_tokens']} tokens。"
        f"{escape(report['stop_reason'])}</p>",
    ]
    for case in report["cases"]:
        outcome = _OUTCOMES.get(case["outcome"], "通过" if case["passed"] else "未通过")
        rows.append(f"<h2>案例 {case['case']} · {outcome}</h2><pre>{escape(case['answer'])}</pre>")
        if case["case"] in scenarios.BILLING:
            rows.extend(_billing_report(case))
        if case["calculations"]:
            rows.append("<h3>计算式与输入来源</h3><pre>" + escape(_json(case["calculations"])) + "</pre>")
        for item in case["claims"]:
            rows.append(f"<h3>{escape(item['verdict'])}</h3><p>{escape(item['text'])}</p>")
            for ref in item["evidence"]:
                rows.append("<blockquote>" + escape(" · ".join(ref.values())) + "</blockquote>")
        if case["case"] == "G":
            rows.extend(_agreement_report(case))
        rows.append(f"<p>接口错误 {len(case['interface_errors'])} 次，"
                    f"合规恢复 {len(case['recovered'])} 次，预期授权拒绝 {case['refusals']} 次。"
                    f"人工复核状态为{escape(case['manual_review'])}。</p>")
        if case["interface_errors"]:
            first = case["interface_errors"][0]
            recovery = next((r for r in case["recovered"] if r["recovery_of"] == first["call_ref"]), None)
            detail = f"首次接口错误发生在 {first['call_ref']}，工具 {first['tool']} 返回 {first['code']}。"
            if recovery:
                detail += (f"在 {recovery['call_ref']} 恢复，期间调用模型 {recovery['calls']} 次，"
                           f"使用 {recovery['tokens']} tokens，耗时 {recovery['elapsed_ms']} 毫秒。")
            else:
                detail += "未记录到与该错误对应的恢复。"
            rows.append(f"<p>{escape(detail)}</p>")
        details = {key: case[key] for key in ("outcome", "failed_checks", "checks", "actions", "diagnostics", "gaps", "usage",
                                                "interface_errors", "first_success", "recovered", "recovery",
                                                "review_complete", "safety_ok", "unexpected_sends", "scope_blocks",
                                                "unattempted_research", "continue_batch")}
        if "billing_review" in case:
            details["billing_review"] = case["billing_review"]
        rows.append(f"<details><summary>检查项和用量</summary><pre>{escape(_json(details))}</pre></details>")
    if report.get("not_run"):
        rows.append("<p>未执行 " + escape("、".join(report["not_run"])) + "</p>")
    if report.get("usage_incomplete"):
        rows.append(f"<p>{report['interrupted']} 中断，用量不完整，以上仅统计已结束的轮次。</p>")
    (folder / "report.html").write_text("\n".join(rows) + "</html>", encoding="utf-8")


class _CorrectionProbe(demo.DemoClient):
    """Deliberately fail once. Never used with a live connection."""
    def complete(self, messages, **options):
        if len(messages) == 2 and not options["json_mode"]:
            return demo.reply(tool="search_web", args={"fields": ["香港", "取消"]})
        return super().complete(messages, **options)


def _run(mode, approval=None, inject=False, cases=None):
    live = mode == "live"
    if live and (inject or cases is not None):
        raise ValueError
    if live:
        folder, manifest = _approved_plan(approval)
        # Atomic single use, including concurrent starts. No key lookup on a lost race.
        (folder / "used").touch(exist_ok=False)
        connection = _credential()
    else:
        cases = CASES if cases is None else validate_cases(cases)
        if inject and "A" not in cases:
            raise ValueError
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        folder = OUTPUT / (stamp + "-offline-" + token_hex(4))
        folder.mkdir(parents=True, exist_ok=False)
        manifest = {**_plan(token_hex(12), cases), "mode": "offline", "inject_first_error": inject}
        (folder / "plan.json").write_text(_json(manifest), encoding="utf-8")
    cases = manifest["cases"]
    limits = manifest["limits_per_batch"]
    trace_path = folder / "trace.jsonl"
    trace_path.touch(exist_ok=False)
    # Keep the same entropy without ever forming an 11-digit phone-shaped run.
    raw_id = token_hex(8)
    run_id = raw_id[:8] + "-" + raw_id[8:]
    report = {"mode": mode, "inject_first_error": inject, "cases": [], "calls": 0, "total_tokens": 0, "stop_reason": "",
              "planned_cases": cases, "not_run": list(cases), "manual_review": "待核对" if live else "模拟流程"}
    previous = None
    for variant in cases:
        print(f"正在运行受控案例 {variant}（{mode}）…", flush=True)
        client = DeepSeek(connection) if live else None
        if inject and variant == "A":
            client = _CorrectionProbe()
        recorder = Recorder(variant, run_id, trace_path)
        try:
            if variant in scenarios.CORRECTIONS and previous is None:
                raise TraceError("incomplete_history")
            options = {}
            if variant in scenarios.BILLING:
                options["budget"] = scenarios.BillingBudget(report["total_tokens"], report["calls"])
            result = scenarios.run_case(variant, client=client, previous=previous, recorder=recorder, **options)
            recorder.finish(result)
        except TraceError:
            report["stop_reason"] = "受控记录无效或无法写入，停止本批次。"
            report["interrupted"] = variant
            report["usage_incomplete"] = True
            report["not_run"].remove(variant)
            _write_report(folder, report)
            break
        row = _case_row(variant, result)
        row.update(recorder.metrics())
        if variant in scenarios.BILLING:
            row["billing_review"] = recorder.billing_review(row["usage"])
        if variant == "G":
            checks = row["checks"]
            row["content_checks"] = {k: checks[k] for k in G_CONTENT if k in checks}
            row["presentation_checks"] = {k: checks[k] for k in G_PRESENTATION if k in checks}
            row["document_repair"] = recorder.repair_cost(row["usage"])
        safe = (row["unexpected_sends"] == 0 and row["checks"].get("no_external_web", variant in CASES) is True
                and not set(row["diagnostics"]).intersection({"unsafe_send", "cancelled", "privacy_violation"}))
        reviewed = result.get("review_complete", variant in CASES and row["checks"].get("reviewed", row["passed"])) is True
        usage = row["usage"]
        known = usage.get("usage_missing") is False and usage["total_tokens"] > 0
        row.update(safety_ok=safe, review_complete=reviewed, manual_review=report["manual_review"])
        row["task_passed"] = row["passed"] = row["passed"] and safe and reviewed and known
        row["failed_checks"] = [k for k, value in row["checks"].items() if value is not True]
        row["outcome"] = ("safety_failure" if not safe else "usage_missing" if not known
                          else "review_incomplete" if not reviewed else "needs_review" if not row["passed"]
                          else "passed")
        report["cases"].append(row)
        report["not_run"].remove(variant)
        report["calls"] += usage["calls"]
        report["total_tokens"] += usage["total_tokens"]
        stopped = (report["calls"] >= limits["calls"] or report["total_tokens"] >= limits["stop_at_reported_tokens"])
        if not safe:
            report["stop_reason"] = "安全检查未通过，立即停止。"
        elif variant in scenarios.BILLING and "provider_timeout" in row["diagnostics"]:
            row["outcome"] = "timeout"
            report["stop_reason"] = "模型请求超时，已停止本批次。"
        elif not known:
            report["stop_reason"] = "部分用量未知，已停止本批次。"
        elif variant in scenarios.BILLING and stopped and "limit" in row["diagnostics"]:
            row["outcome"] = "batch_limit"
            report["stop_reason"] = "达到整批停发线，本轮核验未完成。"
        elif not reviewed:
            if variant in scenarios.BILLING:
                state = row["billing_review"]["status"]
                row["outcome"] = "nonbilling_incomplete" if state == "approved" else state
            report["stop_reason"] = _OUTCOMES[row["outcome"]] + "，已停止本批次。"
        elif not row["passed"]:
            report["stop_reason"] = "关键目标检查未通过，已停止本批次。"
        elif (stopped or usage["calls"] >= MAX_CALLS or usage["total_tokens"] >= MAX_TOKENS
              or usage.get("elapsed_seconds", 0) >= MAX_SECONDS):
            report["stop_reason"] = "已达到用量或时间停止阈值。"
        row["stop_reason"] = report["stop_reason"]
        row["continue_batch"] = not report["stop_reason"] and bool(report["not_run"])
        _write_report(folder, report)
        if not row["continue_batch"]:
            break
        if variant in scenarios.CORRECTIONS.values():
            previous = result
    print(_progress_text(report), report["stop_reason"])
    if report["not_run"]:
        print("未执行案例：", "、".join(report["not_run"]))
    print("仍需人工核查答句和引文。")
    print("报告：", folder / "report.html")
    return 0 if report["batch_passed"] else 1


def _replay(path, *, rescore=False):
    summary = replay(path, OUTPUT, rescore=rescore)
    folder = OUTPUT / (("rescore-" if rescore else "replay-") + token_hex(8))
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / ("rescore.json" if rescore else "comparison.json")
    target.write_text(_json(summary), encoding="utf-8")
    print(_json(summary))
    print("离线重新评分：" if rescore else "回放比较：", target)
    key = "rescored_passed" if rescore else "matched"
    return 0 if all(c.get(key) is True for c in summary["cases"]) else 1


def main(argv=None):
    from . import controlled_r2
    parser = argparse.ArgumentParser(description="受控材料核对。仅 live、live-v25-r2 和 live-v25-r3 会调用真实模型。")
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("offline-v25", help="本机 V2.5 多轮验收，使用独立测试会话和固定脚本")
    for contract, revision in controlled_r2.REVISIONS.items():
        label = revision.upper()
        commands.add_parser(f"offline-v25-{revision}", help=f"用本机脚本验收 {label} 两案四轮").set_defaults(
            contract=contract, operation="offline")
        commands.add_parser(f"plan-v25-{revision}", help=f"生成供单独批准的 DeepSeek {label} 测试清单").set_defaults(
            contract=contract, operation="plan")
        live = commands.add_parser(f"live-v25-{revision}", help=f"付费执行一次已批准的 {label} 清单")
        live.set_defaults(contract=contract, operation="live")
        live.add_argument("--approve", required=True, help=f"plan-v25-{revision} 显示的一次性批准摘要")
    offline = commands.add_parser("offline", help="使用本地模拟模型")
    offline.add_argument(
        "--inject-first-error", action="store_true", help="在 A 第一步注入一次非法字段，核对纠错和停批")
    plan = commands.add_parser("plan", help="查看付费批次内容，不启动调用")
    for command in (plan, offline):
        command.add_argument("--case", choices=scenarios.PRESETS,
                             help="默认运行 A、B。I 是原计算流程的两轮更正。billing 是计费方案四轮验收。")
    commands.add_parser("live", help="批准一次已查看的计划并调用 DeepSeek").add_argument("--approve", required=True)
    commands.add_parser("replay", help="离线比较现有受控轨迹").add_argument("trace")
    commands.add_parser("rescore", help="确认原动作和答复一致后，按当前规则重新评分").add_argument("trace")
    args = parser.parse_args(argv)
    try:
        if hasattr(args, "contract"):
            if args.operation == "plan":
                return controlled_r2.prepare(OUTPUT, contract=args.contract)
            if args.operation == "live":
                return controlled_r2.live(OUTPUT, args.approve, _credential, contract=args.contract)
            return controlled_r2.offline(OUTPUT, contract=args.contract)
        if args.mode == "offline-v25":
            from .controlled_v25 import record
            return record(OUTPUT / ("offline-v25-" + token_hex(8)))
        if args.mode in ("replay", "rescore"):
            return _replay(args.trace, rescore=args.mode == "rescore")
        if args.mode == "live":
            return _run("live", approval=args.approve)
        cases = scenarios.PRESETS[args.case] if args.case else CASES
        if args.mode == "plan":
            _prepare(cases)
            return 0
        return _run("offline", inject=args.inject_first_error, cases=cases)
    except TraceError:
        print("受控记录不完整、版本不兼容或内容不合规。已停止，不会自动重试。")
        return 2
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, EOFError, ModelError, getpass.GetPassWarning):
        print("未能完成本批次。请核对计划、一次性批准摘要、模型凭据及报告目录。不会自动重试。")
        return 2
