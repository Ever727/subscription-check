"""Fixed two-turn rehearsal using local arithmetic, without credentials or network."""
import json

STEPS = [
    {"message": "连续使用八个月多少钱？",
     "material": "前3个月每月16元，之后按标准月费续费。本套餐仅收月费。"},
    {"message": "这是同一套餐的续费页，请接着算。", "material": "标准月费每月27元。"},
]


class DemoClient:
    model = "V3 本机演练"

    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        content = messages[1]["content"]
        data = json.loads(content if isinstance(content, str) else content[0]["text"])
        texts = {d.get("text"): d["id"] for d in data["documents"]}
        first, second = STEPS
        u = texts.get(first["message"])
        a, b = texts.get(first["material"]), texts.get(second["material"])
        checking = data["phase"] in ("review", "recheck")
        first_cost = "3 × 16 = 48" if checking else "{{calc:3*16}}"
        review = {"decision": "approve", "outcome": "clarification"}
        if a and u and data["request"] == first["message"]:
            answer = (f"前三个月每月 16 元，已知小计 {first_cost} 元。〔{a}〕\n\n"
                      f"要算八个月的总费，还需要后五个月的标准月费。〔{u}〕可以补充续费页吗？")
            review.update(outcome="partial", memory={
                "facts": [{"statement": "计划使用八个月", "sources": [u]},
                          {"statement": "前三个月每月 16 元，仅收月费", "sources": [a]}],
                "open_questions": ["标准月费是多少？"]})
        elif a and b and u and data["request"] == second["message"]:
            total = "3 × 16 + 5 × 27 = 183" if checking else "{{calc:3*16+5*27}}"
            later_cost = "5 × 27 = 135" if checking else "{{calc:5*27}}"
            answer = (f"八个月仅收月费，合计 {total} 元。〔{u}〕〔{a}〕〔{b}〕\n\n"
                      f"前三个月 {first_cost} 元。〔{a}〕后五个月 {later_cost} 元。〔{b}〕")
            review.update(outcome="answered", memory={
                "facts": [{"statement": "标准月费每月 27 元", "sources": [b]}],
                "open_questions": [],
                "summary": {"text": "已补齐标准月费，按计划的八个月核对。", "sources": [u, a, b]}})
        else:
            answer = "本机演练只回放示例套餐。请先载入首轮示例，补交续费页时选中首轮历史。"
        if checking:
            if data.get("candidate") != answer or data.get("calculation_issues"):
                review = {"decision": "revise", "issues": [{"problem": "示例不匹配", "suggestion": "重新载入示例"}]}
            answer = json.dumps(review, ensure_ascii=False)
        return {"choices": [{"message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100}}
