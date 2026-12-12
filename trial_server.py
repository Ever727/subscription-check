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
from analysis_jobs import AnalysisJobs
from conversations import ConversationStore, HistoryError, SCHEMA
from materials import read_attachment
from model_api import ModelError, connect
from model_profiles import Connection, read_profile
from sessions import Sessions

NOTICE = "对话和附件仅保留在试用服务器内存中，重启即清除。持同一邀请码可查看历史，请勿转发。可随时删除会话。"
TYPES = (".txt", ".md")
FILE_LIMIT = 16 * 1024
TEXT_LIMIT = 8000
COOKIE_TTL = 7200
LOGIN_ASSETS = {"/": ("trial.html", "text/html; charset=utf-8"),
                "/trial.js": ("trial.js", "text/javascript; charset=utf-8"),
                "/styles.css": app.ASSETS["/styles.css"]}


class MemoryHistory(ConversationStore):
    """Reuse the normal, transactional history code with one SQLite DB per invite."""
    def __init__(self):
        self.lock = RLock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        with self.lock, self.db:
            yield self.db


class TrialModel:
    def __init__(self, client):
        self.client = client
        self.calls = 0

    def create(self, **options):
        if options.get("tools") or self.calls >= 4:
            raise ModelError("这轮已达到试用限制。", 429)
        self.calls += 1
        return self.client.create(**options)


class Guest:
    def __init__(self, connection, turns, factory):
        self.connection = connection
        self.factory = factory
        self.sessions = Sessions(MemoryHistory())
        self.jobs = AnalysisJobs(max_active=1)
        self.remaining = turns

    def config(self):
        profile = self.connection.profile
        config = app.capabilities()
        return {**config, "file_types": {k: config["file_types"][k] for k in TYPES},
                "trial": True, "storage_notice": NOTICE, "remaining_turns": self.remaining,
                "max_files": 1, "max_file_bytes": FILE_LIMIT, "max_total_bytes": FILE_LIMIT,
                "max_message_chars": TEXT_LIMIT, "model_configured": True, "default_model_id": profile.id,
                "models": [{"id": profile.id, "label": profile.label, "model": profile.model,
                            "ready": True, "read_only": True, "images": False, "pdf": False}]}

    def preview(self, data):
        files = data.get("attachments", [])
        if not isinstance(files, list) or len(files) > 1:
            raise ValueError("每次可添加一个 TXT 或 Markdown 文件。")
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or PurePath(item["name"]).suffix.lower() not in TYPES:
                raise ValueError("邀请试用仅支持 TXT 和 Markdown 文件。")
            read_attachment(item, 1, FILE_LIMIT)
        if not isinstance(data.get("message", ""), str) or len(data.get("message", "")) > TEXT_LIMIT:
            raise ValueError("请将提问缩短至 8000 字以内。")
        with self.sessions.lock:
            self.sessions.reap()
            # A visitor can keep one outstanding preview and a bounded number
            # of unsent draft conversations without spending a model turn.
            if data.get("conversation_id") not in self.sessions.sessions and len(self.sessions.sessions) >= 40:
                raise HistoryError(429, "打开的会话过多，请先结束部分会话。")
            self.sessions.previews.clear()
            result = self.sessions.preview(data, self.connection.profile)
            return {**result, "web_mode": "disabled", "storage_notice": NOTICE}

    def post(self, path, data):
        if path in ("/api/preview", "/api/chat/start"):
            if data.get("model_id") != self.connection.profile.id:
                raise ValueError("邀请试用只提供指定模型。")
            with self.jobs.lock:
                if self.remaining <= 0:
                    raise HistoryError(429, "本邀请码的试用次数已用完。仍可查看和删除历史。")
                if path == "/api/preview":
                    return self.preview(data)
                result = app.start_analysis(data, self.connection, self.sessions, self.jobs, allow_web=False,
                                            client_factory=lambda c: TrialModel(self.factory(c)))
                self.remaining -= 1
                return {**result, "remaining_turns": self.remaining}
        if path == "/api/preview/cancel":
            return self.sessions.cancel_preview(data.get("preview_id"))
        if path == "/api/jobs/cancel":
            return self.jobs.cancel(data.get("job_id"))
        if path == "/api/confirm" and data.get("confirmed") is True:
            return self.sessions.review(data)
        if path == "/api/conversations/end":
            return self.sessions.end(data)
        if path == "/api/conversations/delete":
            return app.delete_conversation(data, sessions=self.sessions, jobs=self.jobs)
        raise HistoryError(404, "试用入口不提供此操作。")


class TrialHandler(app.Handler):
    preview_limit = 140_000

    def local_origin(self):
        origin = self.headers.get("Origin")
        return (self.headers.get("Host") == self.server.host and
                (origin == self.server.origin or (origin is None and self.command == "GET")))

    def end_headers(self):
        if hasattr(self, "cookie"):
            flags = "; Path=/; HttpOnly; SameSite=Strict"
            if self.server.secure:
                flags += "; Secure"
            self.send_header("Set-Cookie", f"{self.server.cookie}={self.cookie}; Max-Age={COOKIE_TTL if self.cookie else 0}{flags}")
        self.send_header("Referrer-Policy", "no-referrer")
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
        if not self.local_origin():
            self.send_json(403, {"error": "请从试用入口访问。"})
            return
        path = self.path.partition("?")[0]
        guest = self.server.guest(self.token())
        if path.startswith("/api/"):
            if guest is None:
                self.send_json(401, {"error": "请使用邀请码登录。"})
            elif path == "/api/config":
                self.send_json(200, guest.config())
            elif path.startswith("/api/jobs/"):
                try:
                    self.send_json(200, guest.jobs.read(path.removeprefix("/api/jobs/")))
                except HistoryError as error:
                    self.send_json(error.status, {"error": str(error)})
            elif path == app.HISTORY_PATH or path.startswith(app.HISTORY_PATH + "/"):
                self.get_history(path, guest.sessions)
            else:
                self.send_json(404, {"error": "接口不存在。"})
            return
        asset = (app.ASSETS if guest else LOGIN_ASSETS).get(path)
        if not asset:
            self.send_json(404, {"error": "页面不存在。"})
            return
        name, content_type = asset
        self.send_content(200, content_type, (app.WEB / name).read_bytes())

    def post_handler(self):
        # Explicitly opt into trial routes only. Never dispatch local profile,
        # synchronous chat or other host-only endpoints from this server.
        return self.trial_request

    def trial_request(self, data):
        token = self.token()
        if self.path == "/api/login":
            self.cookie = self.server.login(data.get("code"))
            return {"ok": True}
        if self.path == "/api/logout":
            with self.server.lock:
                self.server.tokens.pop(token, None)
            self.cookie = ""
            return {"ok": True}
        guest = self.server.guest(token)
        if guest is None:
            raise HistoryError(401, "请使用邀请码登录。")
        return guest.post(self.path, data)


def validate_origin(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None or value != "https://" + url.netloc
            or any(ch.isspace() or ch == "\\" for ch in value)):
        raise ValueError("外部试用地址需为完整 HTTPS 来源且不含路径。")
    _ = url.port
    return url.netloc


class TrialServer(ThreadingHTTPServer):
    def __init__(self, port, connection, codes, turns, origin=None, factory=connect):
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
            guest.sessions.reap()
            guest.jobs.reap()

    def server_close(self):
        super().server_close()
        for guest in self.guests.values():
            history = guest.sessions.history
            with history.lock:
                history.db.close()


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
        app.PRIVATE.mkdir(mode=0o700, exist_ok=True)
        path = app.PRIVATE / ("invites-" + secrets.token_hex(5) + ".txt")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as invitations:
            invitations.write("\n".join(codes) + "\n")
        print(f"试用地址 {server.origin}\n邀请码仅在当前进程有效，保存在 {path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
