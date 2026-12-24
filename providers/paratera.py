"""Fixed, separately selected Paratera Chat Completions profile for V3."""
from dataclasses import replace

from model_profiles import Connection
from . import deepseek

BASE_URL = "https://llmapi.paratera.com/v1"
MODEL = "DeepSeek-V4.1-Flash-1017"


def create_connection(key):
    validated = deepseek.create_connection(key)
    profile = replace(validated.profile, id="paratera", label="并行科技 DeepSeek",
                      base_url=BASE_URL, model=MODEL)
    return Connection(profile, validated.key)


class Paratera(deepseek.DeepSeek):
    def __init__(self, connection, *, transport=None):
        if connection.profile != create_connection(connection.key).profile:
            raise ValueError("并行科技配置与预览不一致。")
        self._send = transport or self.request
        super().__init__(connection, transport=self._complete)

    def _complete(self, url, body, *, timeout):
        raw = self._send(url, body, timeout=timeout)
        # A final plain-text message may include an empty tool_calls array.
        if isinstance(raw, dict) and isinstance(raw.get("choices"), list):
            for choice in raw["choices"]:
                if isinstance(choice, dict) and choice.get("finish_reason") == "stop":
                    msg = choice.get("message")
                    if isinstance(msg, dict) and msg.get("tool_calls") == []:
                        del msg["tool_calls"]
        return raw
