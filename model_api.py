"""HTTP adapters, model discovery and connectivity checks for Responses and Chat Completions."""

import json
from http.client import HTTPException
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from materials import word_text
from model_profiles import environment_connection, model_id


MAX_RESPONSE_BYTES = 1024 * 1024
PROBE_IMAGE = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAe0lEQVR4nO3PUQkAIBTAwJfCQGawfxZD+HEIgwW4"
    "zTr764YLGtCCBrSgAS1oQAsa0IIGtKABLWhACxrQgga0oAEtaEALGtCCBrSgAS1oQAsa0IIGtKABLWhACxrQgga0"
    "oAEtaEALGtCCBrSgAS1oQAsa0IIGtKABLXjsAqMcwJf0dPBlAAAAAElFTkSuQmCC"
)


class ModelError(RuntimeError):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep authorization and materials on the configured API host.
        return None


class ModelClient:
    def __init__(self, connection):
        if connection is None or (connection.profile.auth != "none" and not connection.key):
            raise ModelError("模型缺少认证信息，请在模型配置里检查 API Key 或环境变量。", 503)
        self.profile = connection.profile
        self.key = connection.key
        self.model = self.profile.model
        self.timeout = 85
        self.opener = build_opener(NoRedirect())
        self.last_usage = {}
        self.last_response_meta = {}

    def request(self, url, body=None, *, timeout=None):
        self.last_usage = {}
        self.last_response_meta = {}
        headers = {"Accept": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=True).encode("utf-8") if body is not None else None,
            headers=headers,
        )
        try:
            with self.opener.open(request, timeout=self.timeout if timeout is None else timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ModelError("模型返回的内容过长，请缩小材料范围后重试。")
            result = json.loads(raw)
        except HTTPError as error:
            if 300 <= error.code < 400:
                raise ModelError("接口发生跳转，请填写服务商提供的最终 API 地址。") from error
            if error.code in (401, 403):
                raise ModelError("模型服务认证失败，请检查服务端 API 密钥和项目权限。") from error
            if error.code == 429:
                raise ModelError("模型服务额度或调用频次受限，请检查 API 项目额度后重试。") from error
            if error.code == 404:
                raise ModelError("接口或模型不存在，请检查 API 地址、协议和模型 ID。") from error
            if error.code in (400, 413, 422):
                raise ModelError("模型服务无法处理这次请求。请检查模型配置，或减少附件、截取相关页后重试。") from error
            raise ModelError("模型服务暂时无法响应，请稍后重试。") from error
        except (URLError, TimeoutError, OSError, HTTPException) as error:
            raise ModelError("暂时无法连接模型服务，请检查网络后重试。") from error
        except (ValueError, RecursionError) as error:
            raise ModelError("模型服务返回了无法读取的内容，请稍后重试。") from error
        if not isinstance(result, dict):
            raise ModelError("模型服务没有返回预期的 JSON 对象。")
        usage = result.get("usage", {})
        self.last_usage = {key: value for key, value in usage.items() if key in (
            "input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "total_tokens",
            "prompt_cache_hit_tokens", "prompt_cache_miss_tokens") and type(value) is int} if isinstance(usage, dict) else {}
        self.last_response_meta = response_metadata(result)
        return result

    def list_models(self):
        models = self.request(self.profile.base_url + "/models", timeout=20).get("data")
        if not isinstance(models, list):
            raise ModelError("接口没有返回模型列表，可以手动填写模型 ID。")
        return sorted({
            item["id"] for item in models if isinstance(item, dict) and model_id(item.get("id"))
        })[:200]

    def output_limit(self, options):
        return min(self.profile.max_tokens, options.get("max_output_tokens", self.profile.max_tokens))

    def output_mode(self, default):
        return default if self.profile.json_mode == "auto" else self.profile.json_mode

    def check_inputs(self, content):
        for item in content:
            if item["type"] == "input_image" and not self.profile.images:
                raise ModelError("所选模型的图片输入未启用，请换一个支持图片的模型。", 400)
            if item["type"] == "input_file" and item["filename"].endswith(".pdf") and not self.profile.pdf:
                raise ModelError("所选模型的 PDF 输入未启用，可以选择其他模型或粘贴文字。", 400)


def schema_guidance(instructions, output_format):
    return instructions + "\n只返回符合以下 JSON Schema 的 JSON 对象：\n" + json.dumps(output_format["schema"], ensure_ascii=False)


def response_metadata(result):
    """Bounded diagnostic enums/counts only; no response text or reasoning text."""
    metadata = {}
    choices = result.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        choice = choices[0]
        reason = choice.get("finish_reason")
        allowed = ("stop", "length", "content_filter", "tool_calls", "function_call", "insufficient_system_resource", "aborted")
        metadata["finish_reason"] = reason if isinstance(reason, str) and reason in allowed else "unknown"
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        metadata["content_state"] = "missing" if content is None else "non_text" if not isinstance(content, str) else "text" if content.strip() else "blank"
    status = result.get("status")
    if isinstance(status, str):
        metadata["status"] = status if status in ("completed", "incomplete", "failed", "cancelled", "queued", "in_progress") else "unknown"
    incomplete = result.get("incomplete_details")
    if isinstance(incomplete, dict):
        reason = incomplete.get("reason")
        metadata["incomplete_reason"] = reason if isinstance(reason, str) and reason in ("max_output_tokens", "content_filter") else "unknown"
    usage = result.get("usage")
    if isinstance(usage, dict):
        for key in ("completion_tokens_details", "output_tokens_details"):
            details = usage.get(key)
            count = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if type(count) is int and count >= 0:
                metadata["reasoning_tokens"] = count
                break
    return metadata


class ResponsesClient(ModelClient):
    def __init__(self, connection=None):
        super().__init__(connection if connection is not None else environment_connection())

    def create(self, **options):
        messages = options.get("input")
        if isinstance(messages, list):
            for message in messages:
                self.check_inputs(message["content"])
        body = {"model": self.model, "store": False, **options, "max_output_tokens": self.output_limit(options)}
        body.pop("reasoning", None)
        if self.profile.reasoning:
            body["reasoning"] = {"effort": self.profile.reasoning}
        if self.profile.temperature is not None:
            body["temperature"] = self.profile.temperature

        output_format = body.get("text", {}).get("format")
        mode = self.output_mode("schema")
        if output_format and mode != "schema":
            body["instructions"] = schema_guidance(body.get("instructions", ""), output_format)
            if mode == "object":
                body["text"] = {"format": {"type": "json_object"}}
            else:
                body.pop("text", None)
        result = self.request(self.profile.endpoint, body)
        if result.get("status") != "completed":
            raise ModelError("模型未完成本次处理，请检查最大输出设置或减少材料。")
        return result


def chat_content(parts):
    content = []
    for part in parts:
        kind = part["type"]
        if kind == "input_text":
            content.append({"type": "text", "text": part["text"]})
        elif kind == "input_image":
            content.append({"type": "image_url", "image_url": {"url": part["image_url"]}})
        elif part["filename"].endswith(".docx"):
            content.append({"type": "text", "text": word_text(part["file_data"])})
        else:
            content.append({"type": "file", "file": {"filename": part["filename"], "file_data": part["file_data"]}})
    if all(item["type"] == "text" for item in content):
        return "\n\n".join(item["text"] for item in content)
    return content


class ChatClient(ModelClient):
    def create(self, **options):
        if options.get("tools"):
            raise ModelError("当前 Chat Completions 适配器不支持工具调用。")
        instructions = options.get("instructions", "")
        output_format = options.get("text", {}).get("format")
        mode = self.output_mode("object")
        if output_format and mode != "schema":
            instructions = schema_guidance(instructions, output_format)
        messages = [{"role": "system", "content": instructions}]
        for message in options["input"]:
            self.check_inputs(message["content"])
            messages.append({"role": message["role"], "content": chat_content(message["content"])})
        body = {"model": self.model, "messages": messages, self.profile.token_parameter: self.output_limit(options)}
        if output_format and mode == "schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {key: value for key, value in output_format.items() if key != "type"}}
        elif output_format and mode == "object":
            body["response_format"] = {"type": "json_object"}
        if self.profile.temperature is not None:
            body["temperature"] = self.profile.temperature
        if self.profile.reasoning:
            body["reasoning_effort"] = self.profile.reasoning
        result = self.request(self.profile.endpoint, body)
        try:
            choice = result["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, TypeError, IndexError) as error:
            raise ModelError("兼容接口没有返回可读取的模型回复。") from error
        if choice.get("finish_reason") == "length":
            raise ModelError("模型因输出长度或上下文限制而截断，本次结果未完成；没有自动重试。")
        if choice.get("finish_reason") not in ("stop", None) or not isinstance(text, str) or not text.strip():
            raise ModelError("模型未返回完整结果，请检查最大输出设置或模型能力。")
        return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def connect(connection):
    return ResponsesClient(connection) if connection.profile.protocol == "responses" else ChatClient(connection)


def model_items(response, kind):
    output = response.get("output", [])
    return [item for item in output if isinstance(item, dict) and item.get("type") == kind] if isinstance(output, list) else []


def output_text_parts(response):
    for message in model_items(response, "message"):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "output_text" and isinstance(part.get("text"), str):
                yield part


def structured_json(response):
    text = "".join(part["text"] for part in output_text_parts(response)).strip()
    if text.startswith(("```json\n", "```\n")) and text.endswith("```"):
        text = text.split("\n", 1)[1][:-3].strip()
    return json.loads(text)


def test_connection(connection):
    client = connect(connection)
    client.timeout = 30
    content = [{"type": "input_text", "text": "这是接口测试，只返回 JSON 对象 {\"ready\":true}。"}]
    if client.profile.images:
        content.append({"type": "input_image", "image_url": "data:image/png;base64," + PROBE_IMAGE, "detail": "low"})
    response_format = {
        "type": "json_schema", "name": "connection_probe", "strict": True,
        "schema": {
            "type": "object", "properties": {"ready": {"type": "boolean"}},
            "required": ["ready"], "additionalProperties": False,
        },
    }
    start = perf_counter()
    response = client.create(
        instructions="按给定结构完成模型连接测试。", input=[{"role": "user", "content": content}],
        text={"format": response_format}, max_output_tokens=1000,
    )
    try:
        result = structured_json(response)
    except (ValueError, RecursionError) as error:
        raise ModelError("模型已响应，但没有返回可解析的 JSON。可在参数里切换 JSON 输出方式。") from error
    if not isinstance(result, dict) or result.get("ready") is not True:
        raise ModelError("模型已响应，但输出与测试要求的结构不符。")
    checks = ["结构化输出"]
    if client.profile.images:
        checks.append("图片输入")
    return {"passed": True, "checks": checks, "model": client.model, "elapsed_ms": round((perf_counter() - start) * 1000)}
