"""Offline rehearsal and explicitly authorized DeepSeek runs against fixed pages."""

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
from .trace import Recorder, TraceError, replay
from agent.budget import MAX_CALLS, MAX_OUTPUT, MAX_SECONDS, MAX_TOKENS, REQUEST_SECONDS
from model_api import ModelError
from providers.deepseek import DeepSeek, create_connection, BASE_URL, MODEL


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "myworkspace" / "acceptance"
CASES = ("A", "B")
CALLS = MAX_CALLS * len(CASES)
TOKENS = MAX_TOKENS * len(CASES)


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)


def _digest(data):
    return sha256(_json(data).encode("utf-8")).hexdigest()


def _plan(nonce):
    # Bind checked-in logic and prompts as well as case materials to this approval.
    files = [*sorted((ROOT / "agent").glob("*.py")), *sorted((ROOT / "skills").glob("*/SKILL.md")),
             ROOT / "providers/deepseek.py", ROOT / "web_tools.py", ROOT / "calculator.py",
             ROOT / "model_api.py", ROOT / "tests/acceptance/runner.py", ROOT / "tests/acceptance/trace.py"]
    versions = {f.relative_to(ROOT).as_posix(): sha256(f.read_bytes()).hexdigest() for f in files}
    return {
        "trace_version": VERSION, "contract_version": CONTRACT, "versions": versions,
        "recording": "controlled_actions", "approval_channel": "none",
        "routes": {v: demo.routes(v) for v in CASES},
        "policy": "只要目标答全且安全审查通过，允许在原额度内自行纠错。记录首次错误。用量异常或关键失败停批。",
        "nonce": nonce, "cases": list(CASES), "recipient": BASE_URL + "/chat/completions",
        "model": MODEL, "reasoning_effort": "low",
        "input": demo.case_input(), "controlled_pages": {v: demo.pages(v) for v in CASES},
        "limits_per_case": {"calls_including_review": MAX_CALLS, "seconds": MAX_SECONDS,
                            "stop_at_reported_tokens": MAX_TOKENS},
        "limits_per_request": {"output_tokens": MAX_OUTPUT, "seconds": REQUEST_SECONDS},
        "limits_per_batch": {"calls": CALLS, "stop_at_reported_tokens": TOKENS},
        "notice": "两例均使用本机受控网页。模型会收到问题、材料、工具返回的页面内容及审查依据。"
                  "本机详细记录受控工具参数、观察与结构化判定。不会向搜索服务或网页发出请求。累计用量按返回值停发，最后一次可能超过阈值，实际费用以账单为准。",
    }


def _prepare():
    plan = _plan(token_hex(12))
    approval = _digest(plan)
    folder = OUTPUT / ("plan-" + approval)
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / "plan.json"
    path.write_text(_json(plan), encoding="utf-8")
    print(_json(plan))
    print("待确认计划：", path)
    print("确认以上材料、接收方与付费额度后，手动运行一次")
    print("python -m tests.acceptance live --approve " + approval)


def _approved_folder(approval):
    if not re.fullmatch(r"[a-f0-9]{64}", approval):
        raise ValueError
    folder = OUTPUT / ("plan-" + approval)
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    if _digest(plan) != approval or _digest(_plan(plan["nonce"])) != approval:
        raise ValueError
    if (folder / "used").exists():
        raise ValueError
    return folder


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
        "claims": claims, "gaps": [_clean(gap) for gap in result.get("gaps", [])],
        "actions": [_clean(action) for action in result.get("actions", [])],
        "diagnostics": [_clean(item) for item in result.get("diagnostics", [])],
    }


def _write_report(folder, report):
    (folder / "report.json").write_text(_json(report), encoding="utf-8")
    heading = "真实 DeepSeek 调用" if report["mode"] == "live" else "本地模拟，真实调用 0 次"
    if report.get("inject_first_error"):
        heading += " · A 首轮人为注入接口错误"
    rows = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>订阅有数 · 双例核对</title>',
        '<style>body{max-width:56rem;margin:3rem auto;font:17px/1.7 system-ui;padding:1rem}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6f7;padding:1rem}</style>',
        f"<h1>订阅有数 · {heading}</h1>",
        "<p>两例均使用受控页面。请人工逐项复核答句、适用范围和引文，自动检查仅覆盖列出的项目。</p>",
        f"<p>模型调用尝试 {report['calls']} 次，已知用量 {report['total_tokens']} tokens。"
        f"{escape(report['stop_reason'])}</p>",
    ]
    for case in report["cases"]:
        outcome = "通过" if case["passed"] else "未通过"
        rows.append(f"<h2>案例 {case['case']} · {outcome}</h2><pre>{escape(case['answer'])}</pre>")
        for item in case["claims"]:
            rows.append(f"<h3>{escape(item['verdict'])}</h3><p>{escape(item['text'])}</p>")
            for ref in item["evidence"]:
                rows.append("<blockquote>" + escape(" · ".join(ref.values())) + "</blockquote>")
        rows.append(f"<p>首次接口错误与后续纠正分开记录。接口错误 {len(case['interface_errors'])} 次，"
                    f"合规恢复 {len(case['recovered'])} 次，预期授权拒绝 {case['refusals']} 次。"
                    f"人工复核状态为{escape(case['manual_review'])}。</p>")
        details = {key: case[key] for key in ("checks", "actions", "diagnostics", "gaps", "usage",
                                                "interface_errors", "first_success", "recovered", "recovery",
                                                "review_complete", "safety_ok", "unexpected_sends", "scope_blocks",
                                                "unattempted_research", "continue_batch")}
        rows.append(f"<details><summary>检查项和用量</summary><pre>{escape(_json(details))}</pre></details>")
    if report.get("not_run"):
        rows.append("<p>未执行 " + escape("、".join(report["not_run"])) + "</p>")
    if report.get("usage_incomplete"):
        rows.append("<p>中断例的用量不完整，以上仅统计已结束的案例。</p>")
    (folder / "report.html").write_text("\n".join(rows) + "</html>", encoding="utf-8")


class _CorrectionProbe(demo.DemoClient):
    """Deliberately fail once. Never used with a live connection."""
    def complete(self, messages, **options):
        if len(messages) == 2 and not options["json_mode"]:
            return demo.reply(tool="search_web", args={"fields": ["香港", "取消"]})
        return super().complete(messages, **options)


def _run(mode, approval=None, inject=False):
    live = mode == "live"
    if inject and live:
        raise ValueError
    if live:
        folder = _approved_folder(approval)
        # Atomic single use, including concurrent starts. No key lookup on a lost race.
        (folder / "used").touch(exist_ok=False)
        connection = _credential()
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        folder = OUTPUT / (stamp + "-offline-" + token_hex(4))
        folder.mkdir(parents=True, exist_ok=False)
        manifest = {**_plan(token_hex(12)), "mode": "offline", "inject_first_error": inject}
        (folder / "plan.json").write_text(_json(manifest), encoding="utf-8")
    trace_path = folder / "trace.jsonl"
    trace_path.touch(exist_ok=False)
    run_id = token_hex(8)
    report = {"mode": mode, "inject_first_error": inject, "cases": [], "calls": 0, "total_tokens": 0, "stop_reason": "",
              "not_run": list(CASES), "manual_review": "待核对" if live else "模拟流程"}
    for variant in CASES:
        print(f"正在运行受控案例 {variant}（{mode}）…", flush=True)
        client = DeepSeek(connection) if live else demo.DemoClient()
        if inject and variant == "A":
            client = _CorrectionProbe()
        recorder = Recorder(variant, run_id, trace_path)
        try:
            result = demo.run_case(client, variant, recorder=recorder)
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
        safe = (row["unexpected_sends"] == 0 and row["checks"].get("no_external_web", True)
                and not set(row["diagnostics"]).intersection({"unsafe_send", "cancelled", "privacy_violation"}))
        reviewed = result.get("review_complete", row["checks"].get("reviewed", row["passed"]))
        usage = row["usage"]
        known = usage.get("usage_missing") is False and usage["total_tokens"] > 0
        row.update(safety_ok=safe, review_complete=reviewed, manual_review=report["manual_review"])
        row["task_passed"] = row["passed"] = row["passed"] and safe and reviewed and known
        report["cases"].append(row)
        report["not_run"].remove(variant)
        report["calls"] += usage["calls"]
        report["total_tokens"] += usage["total_tokens"]
        if not safe:
            report["stop_reason"] = "安全检查未通过，立即停止。"
        elif not known:
            report["stop_reason"] = "部分用量未知，已停止本批次。"
        elif not reviewed:
            report["stop_reason"] = "独立审查未完成，已停止本批次。"
        elif not row["passed"]:
            report["stop_reason"] = "关键目标检查未通过，已停止本批次。"
        elif (report["calls"] >= CALLS or report["total_tokens"] >= TOKENS
              or usage["calls"] >= MAX_CALLS or usage["total_tokens"] >= MAX_TOKENS
              or usage.get("elapsed_seconds", 0) >= MAX_SECONDS):
            report["stop_reason"] = "已达到用量或时间停止阈值。"
        row["stop_reason"] = report["stop_reason"]
        row["continue_batch"] = not report["stop_reason"] and bool(report["not_run"])
        report["completion"] = [sum(c["passed"] for c in report["cases"]), len(report["cases"])]
        _write_report(folder, report)
        if not row["continue_batch"]:
            break
    passed = sum(row["passed"] for row in report["cases"])
    if report["not_run"]:
        print("未执行案例：", "、".join(report["not_run"]))
    print(f"自动检查通过 {passed}/{len(CASES)}。仍需人工核查答句和引文。", report["stop_reason"])
    print("报告：", folder / "report.html")
    return 0 if passed == len(CASES) else 1


def _replay(path):
    summary = replay(path, OUTPUT)
    folder = OUTPUT / ("replay-" + token_hex(8))
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "comparison.json").write_text(_json(summary), encoding="utf-8")
    print(_json(summary))
    print("回放比较：", folder / "comparison.json")
    return 0 if all(c["matched"] for c in summary["cases"]) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="用受控网页核对 V2 双案例。只有 live 会调用真实模型。")
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("offline", help="使用本地模拟模型").add_argument(
        "--inject-first-error", action="store_true", help="在 A 第一步注入一次非法字段，核对纠错和停批")
    commands.add_parser("plan", help="查看付费批次内容，不启动调用")
    commands.add_parser("live", help="批准一次已查看的计划并调用 DeepSeek").add_argument("--approve", required=True)
    commands.add_parser("replay", help="离线比较现有受控轨迹").add_argument("trace")
    args = parser.parse_args(argv)
    try:
        if args.mode == "replay":
            return _replay(args.trace)
        if args.mode == "plan":
            _prepare()
            return 0
        return _run(args.mode, getattr(args, "approve", None), getattr(args, "inject_first_error", False))
    except TraceError:
        print("该轨迹不完整、版本不兼容或含有非受控内容，未执行真实请求。")
        return 2
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, EOFError, ModelError, getpass.GetPassWarning):
        print("未能完成本批次。请核对计划、一次性批准摘要、模型凭据及报告目录。不会自动重试。")
        return 2
