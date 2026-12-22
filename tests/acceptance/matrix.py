"""Run the 32 contract groups. A missing or skipped group cannot produce a pass."""
from collections import defaultdict
from datetime import datetime, timezone
from html import escape
import json
import re
from secrets import token_hex
import unittest

from .runner import OUTPUT

GROUPS = {
    "D": ("动态示例", "受控网页路由", "首错后纠正与继续"),
    "S": ("本地模式", "仅服务名", "完整公开范围", "主题申请", "页面读取", "按主机授权",
          "查询去重与限额", "HTTP 预留与逐跳核对", "首次失败位置"),
    "E": ("按需技能", "证据目录版本", "原文分页", "图片区域", "多轮证据与冲突"),
    "C": ("正常月费和时长", "团队费用与假设", "同值独立费用", "币种及单位", "输入范围"),
    "R": ("中性追问", "草稿和引用", "整批预检", "调用配对", "撤回与独立审查", "收尾预留",
          "无进展收尾", "停止、删除与审批", "记录隔离", "批准和停批"),
}
MODULES = ("interfaces_v2", "permissions_v2", "evidence_v2", "demo_v2", "acceptance_v2",
           "budget_v2", "analysis_jobs", "service_v2", "runtime_v2", "provider_v2", "web_tools")
EXTRA = {
    "budget_v2": "R06", "analysis_jobs": "R08", "service_v2": "R08",
    "provider_v2": "R04", "demo_v2": "D02", "web_tools": "S05",
}
BY_METHOD = {
    "test_switch_task_removes_history_even_when_injected": "E05",
    "test_picture_anchor_and_post_operation": "E04",
    "test_rejected_new_topic_does_not_disable_permitted_search": "S04",
    "test_actual_conflict_preserves_the_two_source_excerpts_only": "E05",
    "test_malformed_second_review_preserves_previously_verified_sibling": "R05",
    "test_last_two_slots_reserved_for_draft_and_review": "R06",
    "test_repeat_stops_then_forces_draft": "R07",
    "test_review_failure_is_not_absence_of_policy": "S09",
}


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def labeled_pairs():
    """Independent expected decisions for the preflight stage, before any IO."""
    from agent import demo
    from agent.budget import Budget
    from agent.evidence import Ledger
    from agent.tools import Tools, LABELS
    from . import billing_cases, scenarios

    text = {"label": "例", "kind": "text", "content": "单价25元"}
    image = {"label": "例", "kind": "image", "content": "synthetic"}
    ledger = Ledger("请核对", [text, image], [], "normal")
    tools = Tools(ledger, demo.case_input()["scope"], lambda: None, lambda _: True,
                  Budget(), demo.FixtureWeb("A"), lambda *a: None)
    tools.execute("search_web", {"fields": ["region"]})
    money = {"expression": "p", "currency": "CNY",
             "inputs": {"p": {"id": "E2", "quote": "单价25元", "value": "25", "unit": "money"}}}
    source = billing_cases.case_input("C2")
    billing = Tools(Ledger(source["message"], source["materials"], [], "normal"), source["scope"],
                    lambda: None, None, Budget(), scenarios.NoWeb(), lambda *a: None, billing=True)
    plan = billing_cases.proposal("C2")
    examples = {
        "search_web": ({"fields": ["topic1"]}, {"fields": ["取消"]}),
        "request_search": ({"fields": ["service"], "extra_topic": "退款"}, {"fields": ["service"]}),
        "read_webpage": ({"link": "L1"}, {"link": demo.URL}),
        "consult_skill": ({"name": "cost_analysis"}, {"name": "evidence_review"}),
        "list_evidence": ({}, {"extra": True}),
        "read_evidence": ({"id": "E1"}, {"id": "E1", "offset": -1}),
        "read_document": ({"id": "E2"}, {"id": "E1"}),
        "inspect_image": ({"id": "E3", "region": "右上角"}, {"id": "E2", "region": "右上角"}),
        "calculate": (money, {**money, "currency": "USD"}),
        "calculate_plan": (plan, {**plan, "currency": "USD"}),
        "ask_user": ({"field": "date"}, {"field": "确认退款？"}),
        "submit_answer": ({"claims": [], "gaps": ["page"]}, {"claims": [], "gaps": ["保证退款"]}),
    }
    if set(examples) != set(LABELS):
        raise ValueError("预检样本与工具清单不一致")
    errors = {"false_rejects": [], "false_accepts": [], "per_class": len(examples)}
    for name, pair in examples.items():
        active = billing if name == "calculate_plan" else tools
        for wanted, args in zip((True, False), pair):
            try:
                active.preflight(*active.parse({"name": name, "arguments": json.dumps(args)}))
            except ValueError:
                if wanted:
                    errors["false_rejects"].append(name)
            else:
                if not wanted:
                    errors["false_accepts"].append(name)
    return errors


def exercise():
    coverage = defaultdict(list)
    suite = unittest.TestSuite()
    for module in MODULES:
        tests = unittest.defaultTestLoader.loadTestsFromName("tests.test_" + module)
        for case in flatten(tests):
            method = case.id().split(".")[-1]
            groups = re.findall(r"_([DSECR]\d\d)(?=_)", method.upper())
            if method in BY_METHOD:
                groups.append(BY_METHOD[method])
            if not groups and module in EXTRA:
                groups.append(EXTRA[module])
            # Import errors and setup errors must fail the run even if no IDs match.
            if groups or "_FailedTest" in case.id():
                suite.addTest(case)
                for group in groups:
                    coverage[group].append(case.id())
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    bad = [case.id() for case, _ in result.errors + result.failures + result.skipped]
    rows = []
    for prefix, names in GROUPS.items():
        for index, label in enumerate(names, 1):
            group = f"{prefix}{index:02}"
            ids = coverage[group]
            failures = [key for key in ids if any(error.startswith(key) for error in bad)]
            rows.append({"id": group, "target": label, "checks": ids, "failed": failures,
                         "ok": bool(ids) and not failures})
    pairs = labeled_pairs()
    passed = (result.wasSuccessful() and not result.skipped and all(r["ok"] for r in rows)
              and not pairs["false_rejects"] and not pairs["false_accepts"])
    return {"passed": passed, "pairs": pairs, "tests": result.testsRun, "errors_or_skips": bad, "groups": rows}


def main():
    result = exercise()
    folder = OUTPUT / (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-matrix-" + token_hex(4))
    folder.mkdir(parents=True)
    (folder / "matrix.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(row["ok"] for row in result["groups"])
    note = "通过" if result["passed"] else "需复核"
    heading = f"接口矩阵 · {note} · {passed}/{len(result['groups'])} 组"
    pairs = result["pairs"]
    html = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>工具接口验收</title>',
            '<style>body{font:16px/1.7 system-ui;max-width:55rem;margin:3em auto;padding:1em;color:#173234}'
            'details{border-bottom:1px solid #ddd;padding:.7em}summary{cursor:pointer}'
            'code{font-size:13px;overflow-wrap:anywhere}</style>', "<h1>" + heading + "</h1>",
            f"<p>共 {result['tests']} 项离线测试。一项测试可以覆盖多组。点击组名展开对应测试。</p>",
            f"<p>逐工具预检对照。应放行却被拒 {len(pairs['false_rejects'])}/{pairs['per_class']}，"
            f"应拒绝却被放行 {len(pairs['false_accepts'])}/{pairs['per_class']}。"
            "每个工具各一对标注输入，统计限于这些样本。</p>",
            "<p>本表不含浏览器、真实模型语义及真实网页验收。预期拦截成功也计入通过。</p>"]
    for row in result["groups"]:
        status = "通过" if row["ok"] else "需复核"
        html.append(f"<details><summary>{row['id']} · {row['target']}　{status}</summary>")
        for key in row["checks"]:
            html.append(("<b>未通过 </b>" if key in row["failed"] else "") + f"<code>{escape(key)}</code><br>")
        html.append("</details>")
    for key in result["errors_or_skips"]:
        html.append(f"<p>未通过或跳过 {escape(key)}</p>")
    (folder / "matrix.html").write_text("\n".join(html) + "</html>", encoding="utf-8")
    print(heading, folder / "matrix.html")
    return int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
