"""Local, incremental JSON/HTML reports without remote assets or raw responses."""
from collections import Counter
from html import escape
import json
import os
from pathlib import Path


def safe(value, secret=""):
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, dict):
        return {str(k): safe(v, secret) for k, v in value.items() if k not in ("api_key", "key", "Authorization")}
    if isinstance(value, (list, tuple)):
        return [safe(v, secret) for v in value]
    return value


def atomic(path, text):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def pretty(value):
    return escape(json.dumps(value, ensure_ascii=False, indent=2))


STYLE = """body{font:16px/1.65 system-ui,sans-serif;max-width:1120px;margin:32px auto;padding:0 24px;color:#173c35;background:#f7faf8}
h1,h2{line-height:1.3}a{color:#126751}table{border-collapse:collapse;width:100%;background:white;margin:16px 0}td,th{border:1px solid #d8e1dd;padding:9px;text-align:left}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3f0;padding:14px;font-size:13px}details{margin:14px 0;border:1px solid #d8e1dd;padding:10px;background:white}
.bad{color:#a52724}.good{color:#176443}.note{border-left:4px solid #bc8a30;padding:12px;background:#fff6e0}img{max-width:420px;width:100%}small{color:#566b63}"""
STATES = {"passed": "通过", "failed": "未通过", "needs_manual_review": "待抽查", "error": "执行失败",
          "not_run": "未执行", "interrupted": "已中断", "running": "进行中", "pending": "待执行",
          "completed": "已跑完", "stopped": "已停止", "prepared": "准备完成，尚未发送追问", "ready_for_live": "可补测，尚未完成"}
CATEGORIES = {"evidence": "依据与引用", "unknown_boundary": "未知边界", "conclusion": "关键结论",
              "cost": "费用示例", "workflow": "更正与上下文", "false_alarm": "正常材料误报",
              "risk": "真实风险提醒", "isolation": "服务及渠道隔离", "privacy": "读图核对要求"}
LEGACY_NOTICE = ("本批次只验证旧版提取、固定费用公式及会话状态的兼容路径（legacy）。"
                 "兼容处理只读取旧版计划字段。"
                 "真实 API 模式每个新测轮次仅调用一次模型提取；不调用模型计算规划、通用计算工具或最终回答编辑器，"
                 "不能计作当前生产模式的模型计算或完整回答验收。")


def page(title, content):
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">'
            f'<title>{escape(title)}</title><style>{STYLE}</style><body><h1>{escape(title)}</h1>{content}</body></html>')


def metrics(report):
    groups = {}
    for case in report.get("cases", []):
        for turn in case["turns"]:
            for check in turn.get("first_checks", []):
                score = groups.setdefault(check["category"], {"passed": 0, "total": 0})
                score["total"] += 1
                score["passed"] += bool(check["passed"])
    return groups


def write_report(directory, report, secret=""):
    data = safe(report, secret)
    data["metrics_first_application_answer"] = metrics(data)
    calls = data.get("calls", [])
    usage = Counter()
    for call in calls:
        usage.update(call.get("usage", {}))
    data["usage"] = {"attempted_calls": len(calls), "usage_reported_calls": sum(bool(c.get("usage")) for c in calls),
                     "external_call_attempts": len(calls) if data["mode"] == "live" else 0,
                     "reported_tokens": dict(usage), "cost_cny": None,
                     "note": "缺失用量不是零费用；请求失败也可能计费。实际费用请以服务商账单为准。"}
    atomic(directory / "report.json", json.dumps(data, ensure_ascii=False, indent=2))
    state = escape(STATES.get(data["status"], data["status"]))
    mode = "免费固定响应回放（不证明模型或 OCR 效果）" if data["mode"] == "offline" else "真实 API · 公开模拟材料"
    if data.get("recorded_response_replay"):
        mode = "已有真实响应的离线复核（本次未重新调用模型）"
    if data.get("continuation"):
        mode = "补测准备 · 历史响应离线核对" if data["continuation"]["preflight_only"] else "补测 · 历史响应回放加新的 API 追问"
    content = f'<p class="note">{mode}。模拟核对由脚本执行，不是人工验收。浏览器遮盖与理解体验仍需少量人工抽查。</p>'
    if data.get("evaluation_scope") in ("evidence_extraction_and_state", "legacy_extraction_fixed_cost_and_state"):
        content += '<p class="note">' + LEGACY_NOTICE + '</p>'
    content += f'<p>运行状态：<strong>{state}</strong>；范围：{len(data["cases"])} 个用例 / {data["planned_turns"]} 轮；模型调用尝试：{len(calls)} / {data["max_calls"]}。</p>'
    if data["mode"] == "offline":
        content += '<p>以上调用均为固定响应回放；外部 API 调用：<strong>0 次</strong>。</p>'
    if data.get("continuation"):
        content += '<p class="note">历史响应复用不算新的模型成功样本；原报告保留。只有标记“本次真实调用”的轮次产生新的 API 调用。</p>'
        content += '<details open><summary>历史来源与补测范围</summary><pre>' + pretty(data["continuation"]) + '</pre></details>'
    if data.get("unit_tests"):
        content += f'<p>免费回归：{escape(str(data["unit_tests"]))}</p>'
    if data.get("recorded_response_replay"):
        content += '<details open><summary>复核来源与一致性</summary><pre>' + pretty(data["recorded_response_replay"]) + '</pre></details>'
    if data.get("stop_reason"):
        content += f'<p class="bad">停止原因：{escape(data["stop_reason"])}</p>'
    content += '<p>失败不会自动重试。下方“首次结果”始终保留，后续模拟核对不能覆盖首次失败。</p>'
    content += '<table><tr><th>用例</th><th>状态</th><th>完成轮数</th><th>首次失败项</th></tr>'
    for case in data["cases"]:
        failures = [c["label"] for t in case["turns"] for c in t.get("first_checks", []) if not c["passed"]]
        completed = sum("first_answer" in turn for turn in case["turns"])
        content += f'<tr><td>{escape(case["id"] + " " + case["title"])}</td><td>{escape(STATES.get(case["status"], case["status"]))}</td><td>{completed}/{case["planned_turns"]}</td><td>{escape("；".join(failures) or "—")}</td></tr>'
    content += '</table><h2>首次程序结果的检查分项</h2><table><tr><th>类别</th><th>通过 / 检查数</th></tr>'
    for name, score in data["metrics_first_application_answer"].items():
        content += f'<tr><td>{escape(CATEGORIES.get(name, name))}</td><td>{score["passed"]} / {score["total"]}</td></tr>'
    content += '</table><p>这些分母是检查项数，不是独立用户数或真实场景正确率。模型提取另列；回放模式下不评价模型质量。</p>'
    for case in data["cases"]:
        content += f'<details><summary>{escape(case["id"] + " " + case["title"])} · {escape(STATES.get(case["status"], case["status"]))}</summary>'
        if case.get("error"):
            content += '<p class="bad">' + escape(case["error"]) + '</p>'
        for turn in case["turns"]:
            origin = {"recorded_response": "历史响应离线回放", "live": "本次真实调用", "fixed_fixture": "固定响应回放", "pending": "仅预览，尚未发送"}.get(turn.get("origin"), "")
            content += f'<h3>第 {turn["number"]} 轮 · {escape(origin)} · {turn.get("elapsed_ms", 0)} ms</h3>'
            for key, label in (("model_checks", "模型直接提取检查"), ("first_checks", "首次程序结果检查"),
                               ("simulated_review", "脚本模拟核对"), ("after_review_checks", "模拟核对后检查"),
                               ("invariants", "上下文与预览检查")):
                if key in turn:
                    content += f'<details><summary>{label}</summary><pre>{pretty(turn[key])}</pre></details>'
            for key, label in (("preview", "实际发送预览（图片仅记哈希）"), ("extraction", "结构化提取摘要（非完整响应）"),
                               ("first_answer", "首次程序结果"), ("after_review_answer", "模拟核对后结果")):
                if key in turn:
                    content += f'<details><summary>{label}</summary><pre>{pretty(turn[key])}</pre></details>'
        content += '</details>'
    content += '<h2>调用、用量与限制</h2><pre>' + pretty(data["usage"]) + '</pre><pre>' + pretty(calls) + '</pre>'
    content += '<p>本报告只覆盖指定模拟材料。未执行的用例、真实材料、同模型对照和用户理解试用保持待验收；本轮未修改生产发送确认流程。</p>'
    atomic(directory / "report.html", page("订阅退出 · 批次验收报告", content))


def write_plan_html(path, plan, images):
    content = '<p class="note">此文件仅为发送计划，尚未调用模型。只包含仓库内公开模拟材料；截图里的账号也是模拟数据。本计划不验证浏览器遮盖操作。</p>'
    if plan.get("evaluation_scope") in ("evidence_extraction_and_state", "legacy_extraction_fixed_cost_and_state"):
        content += '<p class="note">' + LEGACY_NOTICE + '</p>'
    content += '<pre>' + pretty({k: plan[k] for k in ("approval", "profile", "limits", "planned_turns", "code_digest",
                                                   "evaluation_scope", "analysis_mode") if k in plan}) + '</pre>'
    if plan.get("continuation"):
        continued = plan["continuation"]
        content += f'<p class="note">新补测计划：前 {plan["planned_replay_turns"]} 轮只离线复用已有响应；仅后 {plan["planned_api_calls"]} 轮调用模型。原批次不会重新启动。</p>'
        content += '<details open><summary>本次真正发送的内容与历史摘要</summary><pre>' + pretty(continued["next_preview"]) + '</pre></details>'
        content += '<details><summary>复用的历史结构化响应及校验摘要</summary><pre>' + pretty({k:v for k,v in continued.items() if k != "next_preview"}) + '</pre></details>'
    content += '<p>每轮仅携带同用例此前结果的最小历史摘要。按下列预定流程模拟核对后再追问；不会增加连接探测、重试、搜索或额外测试。核对只接受预设材料能够支持的值和引用。</p>'
    for case in plan["cases"]:
        content += f'<details open><summary>{escape(case["id"] + " " + case["title"])} · {len(case["steps"])} 轮</summary>'
        for index, step in enumerate(case["steps"], 1):
            origin = "历史响应离线回放" if index <= plan.get("planned_replay_turns", 0) else "本次调用模型"
            content += f'<h3>第 {index} 轮 · {origin} · {escape(step["kind"])}</h3><pre>{pretty(step)}</pre>'
            if step.get("image"):
                content += '<img alt="公开模拟截图" src="data:image/png;base64,' + images[step["image"]] + '">'
        content += '</details>'
    content += '<p>调用次数是硬上限；单次输出 token 有上限。累计 token 阈值在收到用量后检查，单次请求可能越过该阈值；它不是人民币费用硬上限。未返回用量时停止后续调用。</p>'
    atomic(path, page("真实 API 批次发送计划 · 尚未执行", content))
