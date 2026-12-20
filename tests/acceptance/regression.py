"""Exercise V2 with the archived public inputs, never with live model or web clients."""

import argparse
from base64 import b64encode
import json
from pathlib import Path

from agent.demo import reply
from agent.runtime import run_turn
from materials import preview_materials
from previews import PreviewStore


ROOT = Path(__file__).resolve().parents[2]
LEGACY = ROOT / "tests/fixtures/subscription-turns.json"
PUBLIC = ROOT / "docs/acceptance"
SCENARIOS = PUBLIC / "scenarios/cases.json"
MODES = {"result": "after", "new_task": "switch", "correction": "correction", "supplement": "normal"}

# Fixture-specific tool inputs and expected values. They test Decimal, source
# binding and history, never a model's ability to choose the assumptions.
# (case, independent run, turn) -> (months, monthly price, expected total)
CALCULATIONS = {
    ("01A", 1, 2): (3, 25, "51"), ("06A", 1, 3): (3, 30, "61"),
    ("S01", 1, 1): (3, 25, "51"), ("S01", 1, 2): (2, 25, "26"),
    ("S02", 1, 1): (3, 25, "51"), ("S02", 3, 1): (3, 25, "51"),
    ("S05", 1, 3): (3, 30, "61"), ("S06", 1, 1): (3, 25, "51"),
}
SPECIAL_MODES = {("S03", 1, 2): "after", ("S03", 1, 3): "after",
                 ("S05", 1, 2): "correction", ("S05", 2, 2): "switch"}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def file_info(path):
    path = path.resolve()
    if not path.is_relative_to(PUBLIC):
        raise ValueError("材料必须位于公开验收目录内")
    return {"name": path.name, "data": b64encode(path.read_bytes()).decode("ascii")}


class NoWeb:
    def search_public_web(self, **kwargs):
        raise AssertionError("禁止真实搜索")

    def read_public_page(self, *args, **kwargs):
        raise AssertionError("禁止真实网页读取")


def packet(messages):
    content = messages[1]["content"]
    return json.loads(content[0]["text"] if isinstance(content, list) else content)


class Probe:
    """Scripted tool requests. Assertions apply only to visible runtime behavior."""

    def __init__(self, key, mode, history, materials):
        self.key, self.mode = key, mode
        self.previous = [] if mode == "switch" else history
        self.materials = materials
        self.reviewed = False
        self.refs = []

    def _calculate(self, docs):
        months, rate, _ = CALCULATIONS[self.key]
        inputs = {"months": {"value": str(months), "unit": "months", "assumption": "模拟月份"}}
        for key, value, quote in (("first", 1, "首月1元"), ("rate", rate, f"每月{rate}元")):
            matches = [d for d in docs if quote in d.get("text", "")]
            require(matches, "计算输入缺少历史依据")
            source = max(matches, key=lambda d: d["turn"])
            if rate == 30 and key == "rate":
                require(source.get("mode") == "correction", "未读到明确更正")
            ref = {"id": source["id"], "quote": quote}
            self.refs.append(ref)
            inputs[key] = {**ref, "unit": "money", "value": str(value)}
        return reply(tool="calculate", args={"currency": "CNY", "expression": "first + rate * (months - 1)",
                                              "inputs": inputs})

    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        data = packet(messages)
        docs = data["documents"]
        if "candidates" in data:
            require(json_mode and not tools and len(messages) == 2, "未使用独立审查上下文")
            self.reviewed = True
            verdicts = []
            for candidate in data["candidates"]:
                for ref in candidate["evidence"]:
                    require(any(d["id"] == ref["id"] and ref["quote"] in d["text"] for d in docs),
                            "候选引文无法在审查原文中定位")
                verdicts.append({"id": candidate["id"], "verdict":
                                 "CONDITIONAL" if "calculation" in candidate else "SUPPORTED"})
            return reply({"verdicts": verdicts, "missing": [], "retry": False})

        names = {tool["function"]["name"] for tool in tools}
        require(not names.intersection({"read_webpage", "search_web"}), "未授权时仍提供联网工具")
        require(data["mode"] == self.mode, "材料用途不一致")
        prior = [item["message"] for item in self.previous]
        require([d["text"] for d in docs if d["kind"] == "user" and d["historical"]] == prior,
                "多轮上下文缺失或新任务混入旧消息")
        previous_images = [m for row in self.previous for m in row["materials"] if m["kind"] == "image"]
        images = [m for m in self.materials if m["kind"] == "image"] + previous_images
        if images:
            actual = [item["image_url"]["url"] for item in messages[1]["content"] if item["type"] == "image_url"]
            require(actual == [item["content"] for item in images], "图片字节或历史版本变化")

        if self.key[0].startswith("R"):
            return reply(tool="ask_user", args={"field": "page"})
        observations = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if not observations:
            if self.key in CALCULATIONS:
                return self._calculate(docs)
            if images:
                image = max((d for d in docs if d["kind"] == "image"), key=lambda d: d["turn"])
                return reply(tool="inspect_image", args={"id": image["id"], "region": "页面状态区域"})
            target = next((d for d in docs if d["kind"] == "text"), docs[0])
            return reply(tool="read_evidence", args={"id": target["id"]})
        observation = observations[-1]
        if images:
            require("region" in observation, "图片核对未返回区域")
            return reply(tool="ask_user", args={"field": "page"}, number=2)
        if self.key in CALCULATIONS:
            months, _, expected = CALCULATIONS[self.key]
            require(observation.get("value") == expected, "固定算式结果不符")
            claim = {"text": f"假设使用 {months} 个月，示例合计 {expected} 元。", "refs": self.refs,
                     "calculation": observation["id"]}
        else:
            quote = observation["text"].splitlines()[0][:120]
            claim = {"text": "模拟原文摘录：" + quote, "refs": [{"id": observation["id"], "quote": quote}]}
        return reply(tool="submit_answer", args={"claims": [claim], "gaps": []}, number=2)


def _exercise(step, key, paths, history):
    message = step.get("message", step.get("prompt"))
    mode = SPECIAL_MODES.get(key, MODES[step.get("kind", "supplement")])
    upload = {"message": message, "attachments": [file_info(path) for path in paths]}
    if any(path.suffix == ".pdf" for path in paths):
        try:
            preview_materials(upload)
        except ValueError as exc:
            require("PDF" in str(exc), "未能识别 PDF 直传拦截原因")
            return ["原始 PDF 直传拦截"], ["浏览器选页、遮盖和读图", "模型往返"]
        raise AssertionError("原始 PDF 绕过了本机选页")

    message, materials = preview_materials(upload)
    checks, skipped = ["材料转换"], []
    if step.get("review"):
        skipped.append("V1 人工核对")
    if key[0] == "S07":
        store = PreviewStore()
        token = store.issue("a" * 32, 0, "fixture", materials)["preview_id"]
        store.invalidate("a" * 32, token)
        try:
            store.consume("a" * 32, 0, "fixture", token, consent=True)
        except ValueError:
            checks.append("取消预览后令牌失效")
        else:
            raise AssertionError("取消的令牌仍可用")
        skipped.append("浏览器遮盖与历史删除")
    client = Probe(key, mode, history, materials)
    result = run_turn(client=client, message=message, materials=materials, history=history,
                      scope={**step.get("scope", {}), "web": False}, mode=mode, transport=NoWeb())
    require(not result["diagnostics"] and not any(result["usage"]["web"].values()),
            "工具执行失败或发生联网")
    checks += ["V2 模拟回合", "零外发"]
    if history:
        checks.append("新任务隔离" if mode == "switch" else "历史回读")
    if key[0].startswith("R"):
        require(result["gaps"] and not result["claims"], "缺少正文时发布了政策结论")
        checks.append("仅有来源线索时请求正文")
        skipped.append("真实网页取证及政策核对")
    elif "inspect_image" in result["actions"]:
        checks += ["图片字节对照", "图片区域定位"]
        skipped.append("图像内容识别")
    else:
        require(client.reviewed and result["claims"], "原文回读或审查缺失")
        checks.append("引文定位与模拟审查")
        if key in CALCULATIONS:
            checks.append("固定输入金额复算")
    if mode == "switch":
        history.clear()
    history.append({"message": message, "materials": materials, "mode": mode})
    return checks, skipped


def run_regression():
    legacy = json.loads(LEGACY.read_text("utf-8"))
    scenarios = json.loads(SCENARIOS.read_text("utf-8"))
    rows = []
    for case in legacy + scenarios["cases"]:
        old = "steps" in case
        sources = [scenarios["sources"][key]["url"] for key in case.get("sources", [])]
        for index, run in enumerate([case] if old else case["runs"], 1):
            history = []
            for turn, step in enumerate(run["steps"], 1):
                key = (case["id"], index, turn)
                paths = [PUBLIC / "images" / step["image"]] if step.get("image") else [
                    SCENARIOS.parent / name for name in step.get("files", [])]
                row = {"case": key[0], "run": index, "turn": turn,
                       "source": (LEGACY if old else SCENARIOS).relative_to(ROOT).as_posix(),
                       "files": [path.resolve().relative_to(ROOT).as_posix() for path in paths],
                       "source_urls_not_fetched": sources, "semantic_accepted": None}
                try:
                    row["executed"], row["not_executed"] = _exercise(step, key, paths, history)
                    row["status"] = "ok"
                except (AssertionError, ValueError, KeyError, TypeError, IndexError, OSError) as error:
                    row.update(status="failed", error=str(error), executed=[], not_executed=["本轮未完成"])
                row["not_executed"].append("真实模型语义验收")
                rows.append(row)
    images = []
    for path in sorted((PUBLIC / "images").glob("*.png")):
        _, material = preview_materials({"attachments": [file_info(path)]})
        require(material[0]["kind"] == "image", "旧图格式不兼容")
        images.append(path.relative_to(ROOT).as_posix())
    return {"rows": rows, "images_checked": images, "legacy_count": len(legacy),
            "legacy_turns": sum(len(case["steps"]) for case in legacy),
            "scenario_count": len(scenarios["cases"]), "external_calls": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查公开历史材料与 V2 的离线兼容性。")
    parser.add_argument("--json", action="store_true", help="输出每项来源和未执行内容")
    args = parser.parse_args(argv)
    report = run_regression()
    failed = sum(row["status"] != "ok" for row in report["rows"])
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for row in report["rows"]:
            label = f"{row['case']}.{row['run']}.{row['turn']}"
            print(label, "已执行", "、".join(row["executed"]), "未执行", "、".join(row["not_executed"]),
                  row.get("error", ""), *row["files"], *row["source_urls_not_fetched"])
        print("图片格式已检查", *report["images_checked"])
        print(f"旧用例 {report['legacy_count']} 例 / {report['legacy_turns']} 轮，综合场景 "
              f"{report['scenario_count']} 例，共 {len(report['rows'])} 轮。离线检查失败 {failed} 轮。"
              "外部调用 0 次，未执行真实语义验收。")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
