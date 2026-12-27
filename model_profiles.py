"""Local model settings. Entered API keys live only in the server process."""

import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from secrets import token_urlsafe
from threading import RLock
from urllib.parse import urlsplit, urlunsplit


OPENAI_BASE = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-6.1-terra"
ENV_ID = "env-openai"
ENDPOINTS = {"responses": "/responses", "chat": "/chat/completions"}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    base_url: str
    model: str
    protocol: str = "responses"
    auth: str = "key"
    key_env: str = ""
    max_tokens: int = 6000
    temperature: float = None
    reasoning: str = ""
    json_mode: str = "auto"
    token_parameter: str = "max_tokens"
    images: bool = True
    pdf: bool = True
    # Retained with web_model_id so editing a profile preserves earlier preferences.
    web: bool = False
    review_reasoning: str = "auto"

    @property
    def endpoint(self):
        return self.base_url + ENDPOINTS[self.protocol]


@dataclass(frozen=True)
class Connection:
    profile: Profile
    key: str = field(repr=False)


def api_base(value, protocol):
    if not isinstance(value, str):
        raise ValueError("请输入 API 地址。")
    value = value.strip()
    if len(value) > 1600 or "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("API 地址格式有误。")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as error:
        raise ValueError("API 地址格式有误。") from error
    if not host or parsed.username is not None or parsed.query or parsed.fragment:
        raise ValueError("API 地址需要完整主机名和路径，认证信息请填在认证字段。")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and host in LOOPBACK):
        raise ValueError("请输入 HTTPS API 地址。本机模型支持以 localhost 或环回地址开头的 HTTP。")
    if port == 0 or "%" in parsed.netloc:
        raise ValueError("API 地址的主机名或端口有误。")
    path = parsed.path.rstrip("/")
    for name, suffix in ENDPOINTS.items():
        if path.endswith(suffix):
            if name != protocol:
                raise ValueError("API 地址与选择的接口协议不同，请核对。")
            path = path[:-len(suffix)]
            break
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), path, "", ""))


def model_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[^\s\u0000-\u001f\u007f]{1,180}", value))


def choice(data, field, values, default):
    value = data.get(field, default)
    if value not in values:
        raise ValueError("模型参数有误，请检查接口协议和参数。")
    return value


def flag(data, field, default):
    value = data.get(field, default)
    if type(value) is not bool:
        raise ValueError("模型能力设置有误。")
    return value


def read_profile(data, identifier, *, require_model=True):
    protocol = choice(data, "protocol", tuple(ENDPOINTS), "responses")
    base_url = api_base(data.get("base_url"), protocol)
    model = data.get("model", "")
    if not isinstance(model, str) or (not model_id(model.strip()) and (require_model or model.strip())):
        raise ValueError("请填写模型 ID，或从接口返回的列表里选择。")
    model = model.strip()
    label = data.get("label", "")
    if not isinstance(label, str) or len(label.strip()) > 70 or any(ord(char) < 32 for char in label):
        raise ValueError("模型名称最多 70 个字符。")
    auth = choice(data, "auth", ("key", "env", "none"), "key")
    key_env = data.get("key_env", "") if auth == "env" else ""
    if auth == "env":
        allowed = isinstance(key_env, str) and re.fullmatch(r"SUBSCRIPTION_MODEL_[A-Z0-9_]{1,48}", key_env)
        if not allowed and not (key_env == "OPENAI_API_KEY" and base_url == OPENAI_BASE):
            raise ValueError("环境变量名应以 SUBSCRIPTION_MODEL_ 开头。OpenAI 官方地址也可用 OPENAI_API_KEY。")
    max_tokens = data.get("max_tokens", 6000)
    if type(max_tokens) is not int or not 128 <= max_tokens <= 32000:
        raise ValueError("最大输出需在 128–32,000 token 之间。")
    temperature = data.get("temperature")
    if temperature is not None and (type(temperature) not in (int, float)
                                    or not 0 <= temperature <= 2 or not math.isfinite(temperature)):
        raise ValueError("温度需在 0–2 之间，也可以留空。")
    native = protocol == "responses"
    return Profile(
        identifier, label.strip() or model or urlsplit(base_url).hostname, base_url, model, protocol,
        auth=auth, key_env=key_env, max_tokens=max_tokens, temperature=temperature,
        reasoning=choice(data, "reasoning", ("", "none", "low", "medium", "high", "xhigh"), ""),
        json_mode=choice(data, "json_mode", ("auto", "schema", "object", "prompt"), "auto"),
        review_reasoning=choice(data, "review_reasoning", ("auto", "follow"), "auto"),
        token_parameter=choice(data, "token_parameter", ("max_tokens", "max_completion_tokens"), "max_tokens"),
        images=flag(data, "images", native), pdf=flag(data, "pdf", native), web=native and flag(data, "web", False),
    )


def environment_connection():
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        return None
    model = os.environ.get("OPENAI_MODEL", "").strip() or DEFAULT_MODEL
    profile = Profile(
        ENV_ID, "OpenAI · " + model, OPENAI_BASE, model,
        auth="env", key_env="OPENAI_API_KEY", reasoning="low", web=True,
    )
    return Connection(profile, key)


class ProfileStore:
    def __init__(self, path):
        self.path = path
        self.keys = {}
        self.lock = RLock()

    def read(self):
        if not self.path.exists():
            return {}, ""
        try:
            contents = json.loads(self.path.read_text(encoding="utf-8"))
            profiles = {item["id"]: read_profile(item, item["id"]) for item in contents["profiles"]}
            return profiles, contents.get("web_model_id", "")
        except (KeyError, ValueError, TypeError, OSError) as error:
            raise ValueError("本机模型配置无法读取，请检查 private-data/model-profiles.json。") from error

    def write(self, profiles, web_id):
        temp_path = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(prefix=".model-profiles-", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump({"profiles": [asdict(profile) for profile in profiles.values()], "web_model_id": web_id}, output, ensure_ascii=False, indent=2)
            os.replace(temp_path, self.path)
        except OSError as error:
            raise ValueError("无法写入本机模型配置。") from error
        finally:
            if temp_path is not None and os.path.exists(temp_path):
                os.unlink(temp_path)

    def key_for(self, profile):
        if profile.auth == "env":
            return os.environ.get(profile.key_env, "").strip()
        if profile.auth == "key":
            return self.keys.get((profile.id, profile.base_url), "")
        return ""

    def public_view(self, profile):
        has_key = bool(self.key_for(profile))
        return {**asdict(profile), "has_key": has_key, "ready": profile.auth == "none" or has_key, "read_only": profile.id == ENV_ID}

    def listing(self):
        with self.lock:
            profiles, web_id = self.read()
            env = environment_connection()
            views = [self.public_view(profile) for profile in profiles.values()]
            if env:
                views.append(self.public_view(env.profile))
            default = next((view["id"] for view in views if view["ready"]), "")
            return {"models": views, "default_model_id": default, "web_model_id": web_id}

    def build(self, data, *, require_model=True):
        with self.lock:
            profiles, _ = self.read()
            identifier = data.get("id", "")
            if not isinstance(identifier, str) or (identifier and identifier not in profiles):
                raise ValueError("找不到此自定义模型，请刷新配置列表。")
            if identifier:
                # V3 renders PDF pages as images and owns web permissions.
                # Preserve older settings when editing the remaining fields.
                old = profiles[identifier]
                data = {"web": old.web, "pdf": old.pdf, **data}
            profile = read_profile(data, identifier or token_urlsafe(10), require_model=require_model)
            if profile.auth != "key":
                return Connection(profile, self.key_for(profile))
            key = data.get("api_key", "")
            if not isinstance(key, str):
                raise ValueError("API Key 格式有误。")
            key = key.strip()
            if key and (len(key) > 2048 or not key.isascii() or any(char.isspace() or ord(char) < 32 for char in key)):
                raise ValueError("API Key 格式有误。")
            return Connection(profile, key or self.key_for(profile))

    def save(self, data):
        with self.lock:
            profiles, web_id = self.read()
            connection = self.build(data)
            profile = connection.profile
            if profile.id not in profiles and len(profiles) >= 40:
                raise ValueError("最多可以保存 40 个自定义模型。")
            profiles[profile.id] = profile
            self.write(profiles, web_id)
            for existing in list(self.keys):
                if existing[0] == profile.id:
                    del self.keys[existing]
            if profile.auth == "key" and connection.key:
                self.keys[(profile.id, profile.base_url)] = connection.key
            return {"selected_id": profile.id, **self.listing()}

    def remove(self, data):
        with self.lock:
            profiles, web_id = self.read()
            identifier = data.get("id")
            if not isinstance(identifier, str) or identifier not in profiles:
                raise ValueError("找不到此自定义模型。")
            del profiles[identifier]
            self.write(profiles, "" if web_id == identifier else web_id)
            for existing in list(self.keys):
                if existing[0] == identifier:
                    del self.keys[existing]
            return self.listing()

    def resolve(self, identifier):
        with self.lock:
            profiles, _ = self.read()
            env = environment_connection()
            if identifier in (None, ""):
                identifier = self.listing()["default_model_id"]
            if identifier == ENV_ID and env:
                return env
            if isinstance(identifier, str) and identifier in profiles:
                profile = profiles[identifier]
                return Connection(profile, self.key_for(profile))
            raise ValueError("请在模型配置里添加并选择要使用的模型。")
