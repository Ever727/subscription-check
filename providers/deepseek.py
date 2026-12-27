"""Non-streaming DeepSeek Chat Completions with client-executed functions.

The native messages belong only to the live protocol conversation. In particular,
the caller must keep reasoning_content intact for tool continuations and out of
logs, saved history, the reviewer prompt and user-facing output.
"""

import math
from time import monotonic

from model_api import ModelClient, ModelError
from model_profiles import Connection, Profile


BASE_URL = "https://api.deepseek.com"
MODEL = "deepseek-flash"
MAX_OUTPUT = 16_000
TIMEOUT = 85


def create_connection(key: str) -> Connection:
    if not isinstance(key, str) or not 0 < len(key.strip()) <= 2048 or not all(
            33 <= ord(char) <= 126 for char in key.strip()):
        raise ModelError("请提供有效的 DeepSeek API Key。", 400)
    return Connection(Profile(
        "deepseek", "DeepSeek Flash", BASE_URL, MODEL, protocol="chat",
        reasoning="low", max_tokens=MAX_OUTPUT, images=True, pdf=False,
    ), key.strip())


class CompletionError(ModelError):
    """A fixed diagnostic and numeric accounting data, never response text."""

    def __init__(self, code, message, usage=None, status=502):
        super().__init__(message, status)
        self.code = code
        self.usage = {k: v for k, v in (usage or {}).items()
                      if k in ("total_tokens", "prompt_tokens", "completion_tokens",
                               "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
                      and type(v) is int and v >= 0} if isinstance(usage, dict) else {}


def _ids(calls):
    if not isinstance(calls, list) or not calls:
        raise ValueError
    ids = set()
    for call in calls:
        fn = call["function"]
        identifier = call["id"]
        if (not isinstance(identifier, str) or not identifier.strip() or identifier in ids
                or call["type"] != "function" or not isinstance(fn["name"], str) or not fn["name"]
                or not isinstance(fn["arguments"], str)):
            raise ValueError
        ids.add(identifier)
    return ids


def _check_history(messages, tools):
    """Reject incomplete or unpaired tool histories before transmitting them."""
    if not isinstance(messages, list) or not messages:
        raise ValueError
    names = set()
    for tool in tools:
        name = tool["function"]["name"]
        if tool["type"] != "function" or not isinstance(name, str) or not name or name in names:
            raise ValueError
        names.add(name)
    pending = set()
    for message in messages:
        role = message["role"]
        if role == "tool":
            pending.remove(message["tool_call_id"])
        elif pending or role not in ("system", "user", "assistant"):
            raise ValueError
        if message.get("tool_calls"):
            if role != "assistant":
                raise ValueError
            pending = _ids(message["tool_calls"])
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if part["type"] == "text":
                    continue
                # Keep provider downloads and raw file uploads outside this adapter.
                if (part["type"] != "image_url" or role == "assistant"
                        or not part["image_url"]["url"].startswith("data:image/png;base64,")):
                    raise ValueError
    if pending:
        raise ValueError


FINISH_ERRORS = {
    "length": "模型输出或上下文已达上限，结果被截断。",
    "content_filter": "模型未完成本次请求，内容已被过滤。",
    "insufficient_system_resource": "模型服务资源不足，本次生成中断。",
    "aborted": "模型服务中断了本次生成。",
}


def _check_reply(raw, allow_tools):
    usage = raw.get("usage") if isinstance(raw, dict) else None
    try:
        choices = raw["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError
        choice = choices[0]
        reason = choice["finish_reason"]
        if reason in FINISH_ERRORS:
            raise CompletionError(reason, FINISH_ERRORS[reason], usage)
        message = choice["message"]
        if message.get("role", "assistant") != "assistant":
            raise ValueError
        content = message.get("content")
        if reason == "tool_calls" and allow_tools:
            _ids(message.get("tool_calls"))
            if content is not None and not isinstance(content, str):
                raise ValueError
        elif reason != "stop" or message.get("tool_calls"):
            raise ValueError
        elif not isinstance(content, str) or not content.strip():
            raise CompletionError("empty", "模型没有返回可用内容。", usage)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        raise CompletionError("protocol", "模型返回的消息或工具调用格式无效。", usage) from None


class TurnClient(ModelClient):
    """One bounded V3 exchange, normalized to the runtime's tool message format."""

    def __init__(self, connection, *, transport=None):
        super().__init__(connection)
        self._transport = transport

    def payload(self, messages, tools, limit, json_mode):
        raise NotImplementedError

    def normalize(self, raw):
        return raw

    def complete(self, messages, *, tools, max_tokens, timeout, json_mode=False):
        if (type(max_tokens) is not int or max_tokens <= 0 or type(timeout) not in (int, float)
                or not math.isfinite(timeout) or timeout <= 0):
            raise CompletionError("limits", "本次请求的输出或时限无效。", status=400)
        try:
            _check_history(messages, tools)
        except (KeyError, TypeError, AttributeError, IndexError, ValueError):
            raise CompletionError("history", "消息或工具调用记录不完整，未发送。", status=400) from None
        body = self.payload(messages, tools, min(max_tokens, self.profile.max_tokens, MAX_OUTPUT), json_mode)
        timeout = min(timeout, TIMEOUT)
        started = monotonic()
        try:
            raw = (self._transport or self.request)(self.profile.endpoint, body, timeout=timeout)
        except (OSError, ModelError, ValueError, TypeError, RecursionError) as error:
            cause = error.__cause__ or error
            if isinstance(getattr(cause, "reason", cause), TimeoutError):
                raise CompletionError("timeout", "模型请求超时，未自动重试。", status=504) from None
            raise CompletionError("transport", "模型请求失败，未自动重试。",
                                  status=getattr(error, "status", 502)) from None
        if monotonic() - started >= timeout:
            usage = raw.get("usage") if isinstance(raw, dict) else None
            raise CompletionError("timeout", "模型请求超时，迟到结果已舍弃。", usage, 504)
        raw = self.normalize(raw)
        _check_reply(raw, bool(tools))
        return raw


class DeepSeek(TurnClient):
    def __init__(self, connection: Connection, *, transport=None):
        if connection.profile.protocol != "chat":
            raise ModelError("DeepSeek 适配器需要 Chat Completions 配置。", 400)
        super().__init__(connection, transport=transport)

    def payload(self, messages, tools, limit, json_mode):
        body = {
            "model": self.model, "messages": messages,
            "max_tokens": limit,
            "reasoning_effort": self.profile.reasoning or "low",
        }
        if tools:
            body.update(tools=tools, tool_choice="auto")
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body
