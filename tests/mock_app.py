"""Free UI fixture server. Never connects to any model provider.

Run: python tests/mock_app.py --port 8770
All history/configuration lives in an isolated temporary directory.
Images deliberately receive a fixed mock observation, NOT OCR results.
"""

import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from conversations import ConversationStore
from sessions import Sessions
from model_profiles import ProfileStore
from subscription import FIELDS, extract, read_clauses
from exit_task import PATTERNS


class MockClient:
    def create(self, **options):
        if options.get("text", {}).get("format", {}).get("name") in ("subscription_reply", "subscription_agent_reply"):
            data = json.loads(options["input"][0]["content"][0]["text"])
            evidence = data["evidence"]
            rows = [{"text": "固定模拟摘录（非真实模型分析）：" + row["quote"], "citations": [row["id"]]} for row in evidence[:7]]
            if data.get("calculation") and rows:
                rows[0]["text"] = "固定模拟测算：" + data["calculation"]["amount"] + "。" + rows[0]["text"]
            payload = {"paragraphs": rows or [{"text": "固定模拟：没有取得可引用资料。", "citations": []}], "follow_up": "", "calculations": []}
            return {"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload)}]}]}
        findings, observations = [], []
        stage, focus = "unknown", "overview"
        for part in options["input"][0]["content"]:
            text = part.get("text", "")
            if text.startswith("上一轮已识别的上下文"):
                previous = json.loads(text.split("\n", 1)[1])
                stage = previous.get("订阅阶段", "unknown")
                focus = previous.get("本轮重点", "overview")
            match = re.match(r"材料 (T1|F\d+)：\n", text)
            if match:
                source, text = match[1], text[match.end():]
                if source == "T1":
                    # Limited fixture intent recognition for free UI demonstrations.
                    if re.search(r"还没开通|准备开通|开通前|订阅前", text):
                        stage = "before"
                    elif re.search(r"已经订阅|已经开通|我在用|正在使用", text):
                        stage = "active"
                    elif re.search(r"我想(?:取消|关闭)|已经关闭|结果页|关闭后的权益", text):
                        stage = "exit"
                    if re.search(r"多少钱|费用|按.{0,4}月算", text):
                        focus = "cost"
                    elif re.search(r"怎么(?:取消|关闭)|提前多久|取消后|关闭后", text):
                        focus = "cancel"
                    elif re.search(r"下一次|下次|下期|续费", text):
                        focus = "renewal"
                clauses = list(read_clauses([(source, text)]))
                for field in FIELDS:
                    for value, citations in extract(field, clauses).items():
                        for citation in citations:
                            raw = str(value).lower() if isinstance(value, bool) else str(value)
                            findings.append({"source_id": source, "field": field, "value": raw, "quote": citation["quote"], "location": ""})
                for field, choices in (("renewal_state", ("closed", "active", "processing")),
                                       ("entitlement", ("retained", "ends")), ("obligation", ("remaining", "none"))):
                    for value in choices:
                        for _, clause in clauses:
                            if re.search(PATTERNS[value], clause):
                                observations.append({"source_id": source, "field": field, "value": value, "quote": clause, "location": ""})
                for _, clause in clauses:
                    date = re.search(r"\d{4}年\d{1,2}月\d{1,2}日", clause)
                    if date and re.search(r"(?:下次|下一次|下期).{0,8}(?:扣费|扣款|续费)", clause):
                        observations.append({"source_id": source, "field": "next_billing_at", "value": date[0],
                                             "quote": clause, "location": ""})
            if part["type"] == "input_image":
                # Intentionally fixed, visibly labelled demonstration; does not claim model accuracy.
                observations.append({"source_id": "F1", "field": "renewal_state", "value": "closed",
                                     "quote": "自动续费已关闭", "location": "模拟结果，非真实读图"})
        payload = {"plan": {"same_subscription": True, "stage": stage, "focus": focus}, "findings": findings,
                   "observations": observations, "cautions": []}
        return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload)}]}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="subscription-ui-") as directory:
        root = Path(directory)
        app.HISTORY = ConversationStore(root / "history.sqlite3")
        app.HISTORY.initialize()
        app.SESSIONS = Sessions(app.HISTORY)
        app.PROFILES = ProfileStore(root / "profiles.json")
        app.PROFILES.save({"label": "免费模拟 · 图片为固定示例", "model": "mock-no-network", "base_url": "http://127.0.0.1:8770/mock",
                           "auth": "none", "protocol": "chat", "images": True, "pdf": True})
        app.connect = lambda _: MockClient()
        app.search_public_web = lambda *args, **kwargs: {"status": "no_sources", "results": [], "pages": [],
                                                        "message": "免费模拟界面不访问公开网络。"}
        with app.LocalServer(("127.0.0.1", args.port), app.Handler) as server:
            print(f"Free mock UI: http://127.0.0.1:{server.server_port} (no external calls)", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
