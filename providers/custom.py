"""Use saved compatible profiles with V3's read-only tools and full review."""

from .deepseek import TurnClient, CompletionError
from .paratera import BASE_URL as PARATERA_URL


def uses_fast_review(profile):
    # This gateway accepts DeepSeek's native thinking switch. Do not send it
    # to generic compatible endpoints or override higher effort requested by users.
    return (profile.protocol == "chat" and profile.base_url == PARATERA_URL
            and profile.model.casefold().startswith("deepseek-v4")
            and profile.reasoning == "low" and profile.review_reasoning == "auto")


def _review_format(profile):
    # Memory is optional and evolves independently. The V3 reviewer checks
    # the decision, sources, issues and memory again before releasing a reply.
    if profile.json_mode == "schema":
        return {"type": "json_schema", "name": "subscription_review", "strict": False,
                "schema": {"type": "object", "required": ["decision"],
                           "properties": {"decision": {"type": "string",
                               "enum": ["approve", "revise", "insufficient_evidence"]},
                               "issues": {"type": "array", "items": {"type": "object"}},
                               "memory": {"type": "object"}, "outcome": {"type": "string"}}}}
    if profile.json_mode != "prompt":
        return {"type": "json_object"}


def _usage(raw):
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return {}
    return {"total_tokens": usage.get("total_tokens"), "prompt_tokens": usage.get("input_tokens"),
            "completion_tokens": usage.get("output_tokens")}


class CustomClient(TurnClient):
    def __init__(self, connection, *, transport=None):
        super().__init__(connection, transport=transport)
        # Lifetime is one authorized turn. Only a continuation containing
        # the corresponding tool call may reuse encrypted provider state.
        self._continuations = {}

    def payload(self, messages, tools, limit, json_mode):
        if not self.profile.images and any(
            part["type"] == "image_url" for m in messages if isinstance(m.get("content"), list)
            for part in m["content"]
        ):
            raise CompletionError("images", "所选模型没有启用图片输入。", status=400)
        body = {"model": self.model}
        if self.profile.temperature is not None:
            body["temperature"] = self.profile.temperature
        fmt = _review_format(self.profile) if json_mode else None
        if self.profile.protocol == "chat":
            body.update(messages=messages)
            body[self.profile.token_parameter] = limit
            if json_mode and uses_fast_review(self.profile):
                body["thinking"] = {"type": "disabled"}
            elif self.profile.reasoning:
                body["reasoning_effort"] = self.profile.reasoning
            if tools:
                body.update(tools=tools, tool_choice="auto")
            if fmt:
                body["response_format"] = (fmt if fmt["type"] == "json_object" else
                    {"type": "json_schema", "json_schema": {k: v for k, v in fmt.items() if k != "type"}})
        else:
            body.update(input=self._input(messages), store=False, max_output_tokens=limit)
            if self.profile.reasoning:
                body["reasoning"] = {"effort": self.profile.reasoning}
                if tools:
                    body["include"] = ["reasoning.encrypted_content"]
            if tools:
                # Only V3 supplies tools. A saved legacy web flag never
                # enables provider-hosted browsing or bypasses consent.
                body["tools"] = [{"type": "function", **t["function"], "strict": False} for t in tools]
                body["tool_choice"] = "auto"
            if fmt:
                body["text"] = {"format": fmt}
        return body

    def _input(self, messages):
        items = []
        for message in messages:
            role, content = message["role"], message.get("content")
            if role == "tool":
                items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                              "output": content})
                continue
            if isinstance(content, list):
                content = [{"type": "input_text", "text": p["text"]} if p["type"] == "text"
                           else {"type": "input_image", "image_url": p["image_url"]["url"]} for p in content]
            if content:
                items.append({"role": role, "content": content})
            for call in message.get("tool_calls", []):
                items.extend(self._continuations.get(call["id"], ()))
                items.append({"type": "function_call", "call_id": call["id"],
                              "name": call["function"]["name"], "arguments": call["function"]["arguments"]})
        return items

    def normalize(self, raw):
        if self.profile.protocol == "chat":
            return raw
        usage = _usage(raw)
        try:
            if raw["status"] != "completed" or not isinstance(raw["output"], list):
                raise ValueError
            parts, calls, state = [], [], []
            for item in raw["output"]:
                if item["type"] == "message":
                    if item.get("role", "assistant") != "assistant":
                        raise ValueError
                    for part in item["content"]:
                        if part["type"] != "output_text" or not isinstance(part["text"], str):
                            raise ValueError
                        parts.append(part["text"])
                elif item["type"] == "reasoning":
                    opaque = item.get("encrypted_content")
                    if isinstance(opaque, str) and opaque:
                        state.append({"type": "reasoning", "encrypted_content": opaque, "summary": []})
                elif item["type"] == "function_call":
                    call_id = item["call_id"]
                    if not isinstance(call_id, str) or item.get("status", "completed") != "completed":
                        raise ValueError
                    if state:
                        self._continuations[call_id] = state
                        state = []
                    calls.append({"id": call_id, "type": "function",
                                  "function": {"name": item["name"], "arguments": item["arguments"]}})
                else:
                    raise ValueError
        except (ValueError, TypeError, KeyError):
            raise CompletionError("protocol", "Responses 接口未返回完整的文本或函数调用。", usage) from None
        message = {"role": "assistant", "content": "".join(parts)}
        if calls:
            message["tool_calls"] = calls
        return {"usage": usage, "choices": [{"message": message, "finish_reason": "tool_calls" if calls else "stop"}]}
