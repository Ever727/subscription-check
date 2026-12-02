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
        findings, observations = [], []
        for part in options["input"][0]["content"]:
            text = part.get("text", "")
            match = re.match(r"材料 (T1|F\d+)：\n", text)
            if match:
                source, text = match[1], text[match.end():]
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
            if part["type"] == "input_image":
                # Intentionally fixed, visibly labelled demonstration; does not claim model accuracy.
                observations.append({"source_id": "F1", "field": "renewal_state", "value": "closed",
                                     "quote": "自动续费已关闭", "location": "模拟结果，非真实读图"})
        payload = {"plan": {"same_subscription": True, "focus": "cancel"}, "findings": findings,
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
        with app.LocalServer(("127.0.0.1", args.port), app.Handler) as server:
            print(f"Free mock UI: http://127.0.0.1:{server.server_port} (no external calls)", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
