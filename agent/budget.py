"""One serial investigation, including its independent review.

Call counts are hard limits. Provider usage is known only after a response, so
the token ceiling is a stop threshold, not a guarantee about the final invoice.
"""

import json
import time


MAX_CALLS = 6
MAX_SECONDS = 240
MAX_TOKENS = 120_000
MAX_OUTPUT = 16_000
REQUEST_SECONDS = 85
REVIEW_INPUT = 8_000
DRAFT_SECONDS = 30


class BudgetExceeded(RuntimeError):
    pass


def _estimate(messages, tools, *, protocol_bytes_delta=0):
    """Estimate again on each continuation, including tool and protocol history.

    Approximate text with UTF-8 bytes and give approved PNGs separate headroom.
    Avoid charging the encoded image string as if it were a text prompt.
    """
    images = 0
    prompt = []
    for message in messages:
        if isinstance(message, dict) and isinstance(message.get("content"), list):
            parts = []
            for part in message["content"]:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    images += 1
                else:
                    parts.append(part)
            message = {**message, "content": parts}
        prompt.append(message)
    size = len(json.dumps([prompt, tools], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return 128 + (size + protocol_bytes_delta + 1) // 2 + 1024 * images


class Budget:
    def __init__(self, *, clock=time.monotonic, estimate=_estimate):
        self._clock = clock
        self._estimate = estimate
        self._started = clock()
        self.calls = 0
        self.total_tokens = 0
        self._missing = False
        self._pending = False
        self._stages = []

    def remaining(self):
        return max(0.0, MAX_SECONDS - (self._clock() - self._started))

    def investigation_remaining(self):
        """Time for the next investigation action, excluding drafting and review."""
        return max(0.0, self.remaining() - REQUEST_SECONDS - DRAFT_SECONDS)

    def _plan(self, stage, messages, tools):
        if stage not in ("agent", "draft", "review"):
            raise ValueError("模型请求阶段无效。")
        if self._pending or self._missing:
            raise BudgetExceeded("上次用量未返回，停止新增请求。")
        if self.total_tokens >= MAX_TOKENS:
            raise BudgetExceeded("本轮累计用量已达停止阈值。")
        slots = {"agent": 2, "draft": 1, "review": 0}[stage]
        if self.calls + slots >= MAX_CALLS:
            raise BudgetExceeded("本轮没有可用于该步骤的模型请求名额。")
        if stage == "review" and tools:
            raise BudgetExceeded("独立审查不执行工具。")

        estimated_input = self._estimate(messages, tools)
        available = MAX_TOKENS - self.total_tokens - estimated_input
        seconds = self.remaining()
        if stage != "review":
            # A reviewer receives a separate, bounded evidence packet. Larger
            # histories require a larger allowance for excerpts and citations.
            available -= MAX_OUTPUT + max(REVIEW_INPUT, estimated_input)
            seconds -= REQUEST_SECONDS
        if stage == "agent":
            # Leave another turn to read observations and form the final draft.
            available -= MAX_OUTPUT + estimated_input
            seconds -= DRAFT_SECONDS
        if seconds <= 0 or available < 128:
            raise BudgetExceeded("本轮时间或用量不足，停止这一阶段的请求。")
        return {"max_tokens": min(available, MAX_OUTPUT), "timeout": min(seconds, REQUEST_SECONDS)}

    def can_investigate(self, messages: list, tools=()) -> bool:
        try:
            self._plan("agent", messages, tools)
            return True
        except BudgetExceeded:
            return False

    def can_finish(self, messages: list) -> bool:
        """Check post-observation headroom without charging a request."""
        try:
            self._plan("draft", messages, [])
            return True
        except BudgetExceeded:
            return False

    def before(self, stage: str, messages: list, tools: list) -> dict:
        limits = self._plan(stage, messages, tools)
        self.calls += 1
        self._pending = True
        self._stages.append({"stage": stage, **limits, "total_tokens": None})
        return limits

    def record(self, raw: dict):
        if not self._pending:
            raise BudgetExceeded("没有等待结算的请求。")
        self._pending = False
        usage = raw.get("usage") if isinstance(raw, dict) else None
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(total) is not int or total <= 0:
            self._missing = True
            return
        self.total_tokens += total
        entry = self._stages[-1]
        entry["total_tokens"] = total
        for name in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
            value = usage.get(name)
            if type(value) is int and value >= 0:
                entry[name] = value

    def report(self) -> dict:
        return {
            "calls": self.calls, "total_tokens": self.total_tokens,
            "usage_missing": self._missing or self._pending,
            "elapsed_seconds": round(self._clock() - self._started, 3),
            "stages": [dict(entry) for entry in self._stages],
        }
