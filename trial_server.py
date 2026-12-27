"""Opt-in, text-only invitation trial. No shared local profiles or disk history."""

import argparse
from contextlib import contextmanager
from http.cookies import SimpleCookie, CookieError
from http.server import ThreadingHTTPServer
import os
from pathlib import PurePath
import secrets
import sqlite3
from threading import RLock
import time
from urllib.parse import urlsplit

import app
from conversations import HistoryError
from storage.v3 import V3Service
from storage.v3_store import V3Store, SCHEMA
from materials import read_attachment
from providers.custom import CustomClient
from model_profiles import Connection, read_profile

NOTICE = "对话和附件仅保留在试用服务器内存中，重启即清除。持同一邀请码可查看历史，请勿转发。可随时删除会话。"
TYPES = (".txt", ".md")
FILE_LIMIT = 16 * 1024
TEXT_LIMIT = 8000
BODY_LIMIT = 140_000
COOKIE_TTL = 7200
# These routes are deliberately narrower than the host application. New host
# features (especially model management) require explicit opt-in for trials.
GUEST_POSTS = {"/api/new", "/api/task/select", "/api/memory/change", "/api/delete", "/api/end",
               "/api/preview", "/api/discard", "/api/start", "/api/cancel"}
GUEST_GETS = {"/api/config", "/api/conversations", "/api/tasks", "/api/memory"}
LOGIN_ASSETS = {"/trial.html", "/trial.js", "/trial.css", "/styles.css", "/mark.svg"}


class MemoryHistory(V3Store):
    """Use the normal V3 schema in a separate, in-memory SQLite database per code."""
    def __init__(self):
        self.lock = RLock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA temp_store = MEMORY")
        self.db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        with self.lock, self.db:
            yield self.db


class Guest(V3Service):
    def __init__(self, connection, turns, factory):
        # No profile store, local conversations or host keys should be read.
        history = MemoryHistory()
        super().__init__(None, history=history, key=connection.key, autosave=True,
                         allow_web=False, allow_models=False,
                         client_factory=lambda *_: factory(connection))
        self.ready = True
        self.jobs.max_active = 1
        self.profile = connection.profile
        self.remaining = turns
        self.preview_owner = None

    def config(self):
        # Keep this immutable throughout the job. Remaining quota is an HTTP
        # display property, not part of the model/consent binding.
        info = super().config()
        budget = {**info["budget"], "searches": 0, "pages": 0, "http_requests": 0,
                  "output_tokens": min(self.profile.max_tokens, info["budget"]["output_tokens"])}
        return {"engine": self.contract, "contract_version": self.contract,
                "trial": True, "storage_notice": NOTICE, "autosave": True, "allow_web": False,
                "allow_models": False, "provider": "trial", "provider_label": self.profile.label,
                "model": self.profile.model, "recipient": self.profile.endpoint, "has_key": True,
                "demo_only": False, "demo_steps": [], "budget": budget, "skill_version": info["skill_version"],
                "max_message_chars": TEXT_LIMIT, "file_types": list(TYPES),
                "max_file_bytes": FILE_LIMIT, "max_files": 1}

    def new(self, **options):
        if options:
            raise HistoryError(403, "邀请试用仅提供进程内存会话。")
        with self.lock:
            self.reap()
            # Reloading the page may leave an unused draft. Reclaim an
            # inactive draft before refusing new conversations.
            if len(self.sessions) >= 40:
                drafts = [(touched, sid) for sid, (session, touched) in self.sessions.items()
                          if not session["saved"] and sid != self.preview_owner and not self.jobs.busy(sid)]
                if not drafts:
                    raise HistoryError(429, "当前打开的会话过多，请先关闭部分会话。")
                self._forget(min(drafts)[1])
            return super().new()

    def _check_quota(self):
        if self.remaining <= 0:
            raise HistoryError(429, "本邀请码的试用次数已用完。仍可查看和删除历史。")

    @staticmethod
    def _validate(data):
        files = data.get("attachments", [])
        if not isinstance(files, list) or len(files) > 1:
            raise ValueError("每次可添加一个 TXT 或 Markdown 文件。")
        for item in files:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or PurePath(item["name"]).suffix.lower() not in TYPES):
                raise ValueError("邀请试用仅支持 TXT 和 Markdown 文件。")
            _, raw = read_attachment(item, 1, BODY_LIMIT)
            if len(raw) > FILE_LIMIT:
                raise ValueError("请将文件缩小至 16 KiB 以内。")
        if not isinstance(data.get("message", ""), str) or len(data.get("message", "")) > TEXT_LIMIT:
            raise ValueError("请将提问缩短至 8000 字以内。")
        if data.get("demo", False) is not False or data.get("model_id"):
            raise ValueError("邀请试用只提供指定模型。")
        scope = data.get("scope", {})
        if not isinstance(scope, dict) or scope.get("web"):
            raise HistoryError(403, "邀请试用仅分析提供的文字，不使用网页工具。")

    def preview(self, data):
        with self.lock:
            self._check_quota()
            # Keep a single outstanding grant for this invitation across tabs.
            if self.preview_owner:
                self.previews.invalidate(self.preview_owner)
            self._validate(data)
            preview = super().preview({**data, "demo": False})
            self.preview_owner = preview["id"]
            return {**preview, "storage_notice": NOTICE}

    def start(self, data):
        with self.lock:
            self._check_quota()
            job = super().start(data)
            self.remaining -= 1
            return {**job, "remaining_turns": self.remaining}


class TrialHandler(app.Handler):
    def _check_origin(self):
        origins = self.headers.get_all("Origin", [])
        valid_origin = not origins and self.command == "GET" or origins == [self.server.origin]
        if (self.headers.get_all("Host", []) != [self.server.host] or not valid_origin
                or self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")):
            raise HistoryError(403, "请从试用入口访问。")

    def _body(self):
        size = self.headers.get("Content-Length", "")
        if size.isdigit() and len(size) <= 9 and int(size) > BODY_LIMIT:
            raise HistoryError(413, "提交内容过大，请缩短文字或减少附件。")
        return super()._body()

    def end_headers(self):
        if hasattr(self, "cookie"):
            flags = "; Path=/; HttpOnly; SameSite=Strict"
            if self.server.secure:
                flags += "; Secure"
            age = COOKIE_TTL if self.cookie else 0
            self.send_header("Set-Cookie", f"{self.server.cookie}={self.cookie}; Max-Age={age}{flags}")
        super().end_headers()

    def token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        value = cookie.get(self.server.cookie)
        return value.value if value else ""

    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/") and self.server.guest(self.token()) is None:
            if path == "/":
                self.path = "/trial.html"
            elif path not in LOGIN_ASSETS:
                self._json(404, {"error": "页面不存在。"})
                return
        super().do_GET()

    def _service(self):
        guest = self.server.guest(self.token())
        if guest is None:
            raise HistoryError(401, "请使用邀请码登录。")
        return guest

    def _api(self, path):
        self._check_origin()
        if self.command == "POST":
            if path == "/api/login":
                self.cookie = self.server.login(self._body().get("code"))
                return {"ok": True}
            if path == "/api/logout":
                self._body()
                with self.server.lock:
                    self.server.tokens.pop(self.token(), None)
                self.cookie = ""
                return {"ok": True}
            allowed = path in GUEST_POSTS
        else:
            allowed = path in GUEST_GETS or path.startswith(("/api/conversations/", "/api/jobs/"))
        guest = self._service()
        if not allowed:
            raise HistoryError(404, "试用入口不提供此操作。")
        if path == "/api/config":
            with guest.lock:
                return {**guest.config(), "remaining_turns": guest.remaining}
        return super()._api(path)


def validate_origin(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None or value != "https://" + url.netloc
            or any(ch.isspace() or ch == "\\" for ch in value)):
        raise ValueError("外部试用地址需为完整 HTTPS 来源且不含路径。")
    _ = url.port
    return url.netloc


class TrialServer(ThreadingHTTPServer):
    def __init__(self, port, connection, codes, turns, origin=None, factory=CustomClient):
        host = validate_origin(origin) if origin else None
        self.lock = RLock()
        self.guests = {code: Guest(connection, turns, factory) for code in codes}
        self.tokens = {}
        super().__init__(("127.0.0.1", port), TrialHandler)
        self.host = host or f"127.0.0.1:{self.server_port}"
        self.origin = origin or "http://" + self.host
        self.secure = bool(origin)
        self.cookie = "__Host-subscription-trial" if origin else "subscription-trial-" + str(self.server_port)

    def guest(self, token):
        with self.lock:
            guest, expires = self.tokens.get(token, (None, 0))
            return guest if expires > time.monotonic() else None

    def login(self, code):
        with self.lock:
            guest = self.guests.get(code) if isinstance(code, str) else None
            if not guest:
                raise HistoryError(401, "邀请码无效或已过期。")
            self.tokens = {key: row for key, row in self.tokens.items() if row[0] is not guest}
            token = secrets.token_urlsafe(32)
            self.tokens[token] = (guest, time.monotonic() + COOKIE_TTL)
            return token

    def service_actions(self):
        for guest in self.guests.values():
            guest.reap()

    def server_close(self):
        super().server_close()
        for guest in self.guests.values():
            with guest.lock, guest.history.lock:
                for identifier in list(guest.sessions):
                    guest._forget(identifier)
                guest.history.db.close()


def main():
    parser = argparse.ArgumentParser(description="启动独立的小范围邀请试用服务。")
    parser.add_argument("--port", type=int, default=8771)
    parser.add_argument("--origin", help="仅在已有 HTTPS 反向代理时指定完整来源")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--protocol", choices=("chat", "responses"), default="chat")
    parser.add_argument("--invites", type=int, choices=range(1, 21), default=5)
    parser.add_argument("--turns", type=int, choices=range(1, 21), default=5)
    args = parser.parse_args()
    key = os.environ.get("SUBSCRIPTION_TRIAL_API_KEY", "").strip()
    if not key:
        parser.error("请在启动环境中单独设置 SUBSCRIPTION_TRIAL_API_KEY。")
    profile = read_profile({"protocol": args.protocol, "base_url": args.base_url, "model": args.model,
                            "images": False, "pdf": False, "max_tokens": 6000}, "trial")
    codes = [secrets.token_urlsafe(24) for _ in range(args.invites)]
    with TrialServer(args.port, Connection(profile, key), codes, args.turns, args.origin) as server:
        private = app.ROOT / "private-data"
        private.mkdir(mode=0o700, exist_ok=True)
        path = private / ("invites-" + secrets.token_hex(5) + ".txt")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as invitations:
            invitations.write("\n".join(codes) + "\n")
        print(f"试用地址 {server.origin}\n邀请码仅在当前进程有效，保存在 {path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
