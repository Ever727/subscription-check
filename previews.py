"""Single-use, time-limited grants for an immutable preview of a task."""

from copy import deepcopy
import json
from secrets import token_urlsafe
from threading import Lock
import time

from conversations import HistoryError, conversation_id
from materials import preview_materials


PREVIEW_TTL = 5 * 60
MAX_PREVIEW_BYTES = 50 * 1024 * 1024


class PreviewStore:
    """At most one pending payload per conversation, bound to a revision and profile."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = Lock()
        self.pending = {}

    def _reap(self):
        now = self.clock()
        for key, draft in list(self.pending.items()):
            if now >= draft["expires"]:
                del self.pending[key]

    def reap(self):
        with self.lock:
            self._reap()

    def invalidate(self, identifier, token=None):
        with self.lock:
            if token is None or self.pending.get(identifier, {}).get("token") == token:
                self.pending.pop(identifier, None)

    def prepare(self, identifier, revision, profile, data):
        """Standalone adapter for callers that only need the current materials."""
        message, materials = preview_materials(data)
        content = [{"type": "input_text", "text": message}] if message.strip() else []
        for item in materials:
            if item["kind"] == "text":
                content.append({"type": "input_text", "text": item["content"]})
            elif profile.images:
                content.append({"type": "input_image", "image_url": item["content"]})
            else:
                raise ValueError("模型未启用图片能力。")
        preview = self.issue(identifier, revision, profile, content)
        preview.update(recipient=profile.endpoint, model=profile.model, content=content)
        return preview

    def issue(self, identifier, revision, profile, content):
        conversation_id(identifier)
        if type(revision) is not int or revision < 0:
            raise ValueError("会话版本无效。")
        with self.lock:
            self._reap()
            self.pending.pop(identifier, None)
            if len(json.dumps(content, ensure_ascii=False).encode()) > MAX_PREVIEW_BYTES:
                raise HistoryError(413, "待发送内容超过 50 MiB，请减少材料。")
            token = token_urlsafe(32)
            self.pending[identifier] = {
                "token": token, "revision": revision, "profile": profile,
                "content": deepcopy(content), "expires": self.clock() + PREVIEW_TTL,
            }
            return {"preview_id": token, "revision": revision, "expires_in": PREVIEW_TTL}

    def consume(self, identifier, revision, profile, token, *, consent):
        """Return only the original payload. The caller supplies the current server state."""
        with self.lock:
            self._reap()
            draft = self.pending.get(identifier)
            if not draft or draft["token"] != token:
                raise HistoryError(409, "发送预览已失效或已使用，请重新预览。")
            del self.pending[identifier]
            if consent is not True:
                raise ValueError("请先预览并确认要外发的材料。")
            if type(revision) is not int or draft["revision"] != revision or draft["profile"] != profile:
                raise HistoryError(409, "模型或会话已更新，请重新预览。")
            return draft["content"]
