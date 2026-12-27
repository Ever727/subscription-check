"""One operator-owned connection and one optional in-memory visitor connection."""
from dataclasses import dataclass
from http.client import HTTPSConnection
import json
import re
import secrets
import socket
import time
from typing import Optional
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler

from conversations import HistoryError
from model_api import ModelError, PROBE_IMAGE
from model_profiles import Connection, ENDPOINTS, OPENAI_BASE, read_profile
from providers import deepseek, paratera
from providers.custom import CustomClient, uses_fast_review
import web_tools


DEFAULT_ENDPOINTS = (paratera.BASE_URL, OPENAI_BASE, deepseek.BASE_URL)
MAX_OUTPUT = 6000
PERSONAL_FIELDS = {"model", "base_url", "protocol", "images", "api_key"}


@dataclass(frozen=True)
class ModelSettings:
    hosted: Optional[Connection]
    endpoints: tuple


def _base(value):
    # Only operators supply origins. Require an unambiguous, canonical API
    # prefix rather than accepting arbitrary URLs or provider-specific routes.
    value = value.strip().rstrip("/")
    try:
        path = urlsplit(value).path
        if (value.startswith("https://") and value == web_tools.public_url(value).rstrip("/")
                and re.fullmatch(r"(?:/[a-zA-Z0-9._~-]+)*", path)
                and not {".", ".."}.intersection(path.split("/"))
                and not path.endswith(tuple(ENDPOINTS.values()))):
            return value
    except ValueError:
        pass
    raise ValueError("模型服务地址须为公开的 HTTPS 基址，例如 https://api.openai.com/v1。")


def _connection(base_url, model, protocol, images, api_key, *, identifier):
    if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]{1,2048}", api_key):
        raise ValueError("请填写有效的 API Key，不含空白字符。")
    if (not isinstance(model, str) or not model.isprintable()
            or model.strip() == api_key or (len(api_key) >= 8 and api_key in model)):
        raise ValueError("请核对模型 ID。")
    low = base_url == paratera.BASE_URL and protocol == "chat" and model.strip().casefold().startswith("deepseek")
    profile = read_profile({"base_url": base_url, "protocol": protocol, "model": model,
                            "images": images, "pdf": False, "max_tokens": MAX_OUTPUT,
                            "reasoning": "low" if low else ""}, identifier)
    return Connection(profile, api_key)


def model_settings(env):
    """Snapshot only the public trial settings, never a local profile or environment key name."""
    raw = env.get("PUBLIC_MODEL_ENDPOINTS", ",".join(DEFAULT_ENDPOINTS))
    endpoints = tuple(dict.fromkeys(_base(url) for url in raw.split(",") if url.strip()))
    key = env.get("SUBSCRIPTION_TRIAL_API_KEY", "").strip()
    hosted = None
    if key:
        images = env.get("PUBLIC_MODEL_IMAGES", "true").strip().lower()
        if images not in ("true", "false", "1", "0"):
            raise ValueError("PUBLIC_MODEL_IMAGES 需填写 true 或 false。")
        hosted = _connection(_base(env.get("PUBLIC_MODEL_BASE_URL", paratera.BASE_URL)),
                             env.get("PUBLIC_MODEL_ID", "DeepSeek-V4.1-Flash-1017-EV"),
                             env.get("PUBLIC_MODEL_PROTOCOL", "chat"), images in ("true", "1"),
                             key, identifier="cloud-hosted")
    if not hosted and not endpoints:
        raise ValueError("请配置托管模型密钥或允许至少一个个人模型接口。")
    return ModelSettings(hosted, endpoints)


def _public_socket(target, timeout, source_address):
    # Pin the same public IPs checked by the web reader, including on a DNS
    # change. HTTPSConnection still authenticates the original DNS hostname.
    deadline = time.monotonic() + timeout
    for family, kind, protocol, _, address in web_tools._resolve(*target, timeout):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
            return sock
        except OSError:
            sock.close()
    raise OSError("模型连接失败。")


class _Endpoint:
    """A single POST destination. No proxy, redirect or discovery handling."""

    def __init__(self, url):
        self.url = url

    def open(self, request, *, timeout):
        if request.full_url != self.url or request.get_method() != "POST":
            raise ModelError("请使用已选模型的正式接口。")
        request.timeout = timeout

        def connection(host, *, timeout):
            conn = HTTPSConnection(host, timeout=timeout)
            conn._create_connection = _public_socket
            return conn

        response = HTTPSHandler().do_open(connection, request)
        if response.status != 200:
            response.close()
            raise HTTPError(self.url, response.status, "模型接口请求失败。", response.headers, None)
        return response


def _client(connection):
    client = CustomClient(connection)
    client.opener = _Endpoint(connection.profile.endpoint)
    return client


def _probe(connection):
    parts = [{"type": "text", "text": '仅返回 JSON 对象 {"ready":true}。'}]
    if connection.profile.images:
        parts.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + PROBE_IMAGE}})
    try:
        raw = _client(connection).complete([{"role": "user", "content": parts}], tools=[],
                                           max_tokens=1000, timeout=30, json_mode=True)
        reply = json.loads(raw["choices"][0]["message"]["content"])
        usage = raw.get("usage")
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        if isinstance(reply, dict) and reply.get("ready") is True and type(total) is int and total > 0:
            return {"ok": True, "message": "连接成功，模型已返回测试结果和用量。"}
    except (ValueError, KeyError, TypeError, RecursionError, OSError, ModelError):
        pass
    raise ModelError("连接测试未通过，请核对模型、密钥及图片能力。接口需返回结构化结果和用量。")


def _public(connection):
    if not connection:
        return None
    p = connection.profile
    return {"model": p.model, "base_url": p.base_url, "protocol": p.protocol, "images": p.images}


class VisitorModels:
    """Mutations are serialized by the owning visitor, independently of all other visitors."""

    def __init__(self, settings):
        self.settings = settings
        self.personal = None
        self.mode = "hosted" if settings.hosted else "personal"

    @property
    def selected(self):
        return self.settings.hosted if self.mode == "hosted" else self.personal

    def config(self):
        current = self.selected
        p = current.profile if current else None
        return {"has_key": bool(p), "model": p.model if p else "", "recipient": p.endpoint if p else "",
                "custom_id": p.id if p else "cloud-unconfigured", "images": bool(p and p.images),
                "provider_label": "平台提供" if self.mode == "hosted" else "个人模型",
                "fast_review": bool(p and uses_fast_review(p)),
                "cloud_model": {"mode": self.mode, "hosted": _public(self.settings.hosted),
                                "personal": _public(self.personal), "endpoints": list(self.settings.endpoints)}}

    def client(self):
        if not self.selected:
            raise HistoryError(403, "请先配置个人模型。")
        return _client(self.selected)

    def _personal(self, data):
        if set(data) - {"mode"} != PERSONAL_FIELDS or data.get("mode", "personal") != "personal":
            raise ValueError("请完整填写个人模型配置。")
        if data["base_url"] not in self.settings.endpoints:
            raise ValueError("请从允许的模型服务中选择地址。")
        # A replacement, even for the same model, may belong to a different
        # account. Give it a new identity so history selection is reset.
        return _connection(**{k: data[k] for k in PERSONAL_FIELDS}, identifier="personal-" + secrets.token_hex(12))

    def action(self, path, data):
        if not isinstance(data, dict):
            raise ValueError("模型参数格式不正确。")
        if path == "/api/cloud/test":
            return _probe(self._personal(data))
        if path != "/api/cloud/model":
            raise HistoryError(404, "该模型操作不可用。")
        mode = data.get("mode")
        if mode == "personal":
            if set(data) != {"mode"}:
                self.personal = self._personal(data)
            elif not self.personal:
                raise ValueError("请先配置个人模型。")
        elif set(data) == {"mode"} and mode == "forget":
            self.personal = None
            mode = "hosted" if self.settings.hosted else "personal"
        elif set(data) != {"mode"} or mode != "hosted" or not self.settings.hosted:
            raise ValueError("试用模型不可用，请检查选择。")
        self.mode = mode
        return self.config()
