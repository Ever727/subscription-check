"""One serial investigation, including its independent review.

Call counts are hard limits. Provider usage is known only after a response, so
the token ceiling is a stop threshold, not a guarantee about the final invoice.
"""

import json
import time


MAX_CALLS = 6
REVISION_CALLS = 2  # One repair and its independent recheck, never more investigation.
WEB_LIMITS = {"search": 2, "read": 4, "http": 12}
MAX_SECONDS = 240
MAX_TOKENS = 120_000
MAX_OUTPUT = 16_000
REQUEST_SECONDS = 85
REVIEW_INPUT = 8_000
DRAFT_SECONDS = 30


class BudgetExceeded(RuntimeError):
    def __init__(self, message="本轮预算不足。", reason="limit"):
        super().__init__(message)
        self.reason = reason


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
    def __init__(self, *, clock=time.monotonic, estimate=_estimate, started_at=None):
        self._clock = clock
        self._estimate = estimate
        self._started = clock() if started_at is None else started_at
        self.calls = 0
        self.total_tokens = 0
        self._missing = False
        self._pending = False
        self._stages = []
        self._revision_extension = None

    def remaining(self):
        return max(0.0, MAX_SECONDS - (self._clock() - self._started))

    def investigation_remaining(self):
        """Time for a tool or approval, after the current model call has settled."""
        return self.assess("approval")["timeout"]

    def tool_rounds(self):
        """Call-count ceilings. Time and token limits are evaluated before each request."""
        remaining = MAX_CALLS - self.calls
        return {"max_tool_rounds": max(0, remaining - 2),  # draft and review
                "rounds_with_revision": max(0, remaining - 2 - REVISION_CALLS)}

    def request_revision(self, messages, review_messages, approve):
        """Ask once, only for the missing slots, after checking the other limits."""
        missing = self.calls + REVISION_CALLS - MAX_CALLS
        if not 0 < missing <= REVISION_CALLS or self._revision_extension is not None:
            return
        try:
            self._plan("repair", messages, [], review_messages=review_messages, extra=missing)
        except BudgetExceeded:
            return  # An extension would not solve the time, usage or stage constraint.
        self._revision_extension = 0
        if approve(missing) is True:
            self._revision_extension = missing

    def _plan(self, stage, messages, tools, *, review_messages=None, extra=0):
        # A browser decision costs time but no model call. A local repair has
        # one successor (recheck) and must never reopen investigation.
        calls_needed = {"agent": 3, "approval": 2, "draft": 2, "repair": 2, "review": 1, "recheck": 1}
        if stage not in calls_needed:
            raise ValueError("模型请求阶段无效。")
        if self._pending or self._missing:
            raise BudgetExceeded("上次用量未返回，停止新增请求。", "usage_missing")
        if self.total_tokens >= MAX_TOKENS:
            raise BudgetExceeded("本轮累计用量已达停止阈值。", "token_limit")
        allowance = (extra or self._revision_extension or 0) if stage in ("repair", "recheck") else 0
        if self.calls + calls_needed[stage] > MAX_CALLS + allowance:
            raise BudgetExceeded("本轮没有可用于该步骤的模型请求名额。", "call_limit")
        previous = self._stages[-1]["stage"] if self._stages else None
        if (previous == "recheck" or previous == "repair" and stage != "recheck"
                or stage == "recheck" and previous != "repair"
                or stage == "repair" and previous != "review"):
            raise BudgetExceeded("本轮只能在审查后修订一次，并独立复审一次。", "stage_order")
        if stage in ("review", "repair", "recheck") and tools:
            raise BudgetExceeded("独立审查、修订和复审不执行工具。", "tools_forbidden")
        if stage == "repair" and not review_messages:
            raise BudgetExceeded("修订前需提供待复审材料以预留用量。", "review_required")

        estimated_input = (_estimate([], []) if stage == "approval" and not messages and not tools
                           else self._estimate(messages, tools))
        available = MAX_TOKENS - self.total_tokens
        deadline = self._started + MAX_SECONDS
        if stage != "approval":
            available -= estimated_input
        if stage in ("agent", "approval", "draft", "repair"):
            # Until the candidate exists, retain the conservative legacy
            # estimate. Reprice the actual rebuilt packet before rechecking.
            review_input = (self._estimate(review_messages, []) if review_messages
                            else estimated_input)
            available -= MAX_OUTPUT + max(REVIEW_INPUT, review_input)
            deadline -= REQUEST_SECONDS
        if stage in ("agent", "approval"):
            available -= MAX_OUTPUT + estimated_input
            deadline -= DRAFT_SECONDS
            # A long first request can fit investigation, drafting and review
            # without two full 16k generation slots. Keep the entire review
            # reserve and divide only the writer's remaining room. Later calls
            # are priced again using the actual provider usage and documents.
            if stage == "agent" and not self.calls and review_messages and available < 128:
                available = (available + MAX_OUTPUT) // 2
        seconds = deadline - self._clock()
        if seconds <= 0:
            raise BudgetExceeded("剩余时间不足以完成本轮必要步骤。", "deadline")
        if available < (0 if stage == "approval" else 128):
            raise BudgetExceeded("剩余用量不足以完成本轮必要步骤。", "insufficient_tokens")
        if stage == "approval":
            return {"max_tokens": 0, "timeout": seconds, "deadline": deadline}
        return {"max_tokens": min(available, MAX_OUTPUT), "timeout": min(seconds, REQUEST_SECONDS)}

    def assess(self, stage, messages=(), tools=(), *, review_messages=None):
        """Probe one path without reserving a call or retaining any messages."""
        try:
            limits = self._plan(stage, messages, tools, review_messages=review_messages)
        except BudgetExceeded as exc:
            return {"stage": stage, "allowed": False, "reason": exc.reason, "message": str(exc),
                    "max_tokens": 0, "timeout": 0}
        return {"stage": stage, "allowed": True, "reason": "", **limits}

    def can_investigate(self, messages: list, tools=(), *, review_messages=None) -> bool:
        return self.assess("agent", messages, tools, review_messages=review_messages)["allowed"]

    def can_finish(self, messages: list, *, review_messages=None) -> bool:
        """Check post-observation headroom without charging a request."""
        return self.assess("draft", messages, [], review_messages=review_messages)["allowed"]

    def before(self, stage: str, messages: list, tools: list, *, review_messages=None) -> dict:
        if stage == "approval":
            raise ValueError("等待审批不占模型请求名额。")
        plan = self.assess(stage, messages, tools, review_messages=review_messages)
        if not plan["allowed"]:
            raise BudgetExceeded(plan["message"], plan["reason"])
        limits = {k: plan[k] for k in ("max_tokens", "timeout")}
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
