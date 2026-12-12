"""Run the local prototype with Python's standard library."""

import argparse
import json
import os
import re
import sqlite3
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from agent import capabilities
from chat_agent import analyze_chat
from answer_writer import compose_answer
from conversations import ID_PATTERN, TURN_PATTERN, ConversationStore, HistoryError, conversation_id, turn_number
from materials import MAX_TOTAL_SIZE
from model_api import ModelError, connect, model_configured, test_connection
from model_profiles import ENV_ID, ProfileStore
from sessions import Sessions
from web_tools import search_public_web
from analysis_jobs import AnalysisJobs


WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/models.js": ("models.js", "text/javascript; charset=utf-8"),
    "/privacy.js": ("privacy.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/examples.json": ("examples.json", "application/json; charset=utf-8"),
}
MAX_BODY = 4 * ((MAX_TOTAL_SIZE + 2) // 3) + 180_000
PRIVATE = WEB.parent / "private-data"
PROFILES = ProfileStore(PRIVATE / "model-profiles.json")
HISTORY = ConversationStore(PRIVATE / "conversations.sqlite3")
SESSIONS = Sessions(HISTORY)
JOBS = AnalysisJobs()
HISTORY_PATH = "/api/conversations"
CHAT_PATH = re.compile(rf"{HISTORY_PATH}/({ID_PATTERN})")
FILE_PATH = re.compile(rf"{HISTORY_PATH}/({ID_PATTERN})/({TURN_PATTERN})/([1-9][0-9]{{0,2}})")
HISTORY_FAILURE = "暂时无法读取或保存本机对话，请重试。"


def preview_request(data):
    connection = PROFILES.resolve(data.get("model_id"))
    web_id = PROFILES.listing()["web_model_id"]
    web_connection = PROFILES.resolve(web_id) if web_id else None
    # Bind the public-query destination to the same preview the user approves.
    with SESSIONS.lock:
        preview = SESSIONS.preview(data, connection.profile)
        SESSIONS.previews[preview["preview_id"]]["web_connection"] = web_connection
    if web_connection is None:
        preview.update(web_mode="builtin", web_recipient="Exa 搜索与目标网站")
    else:
        preview.update(web_mode="model", web_recipient=web_connection.profile.endpoint, web_model=web_connection.profile.model)
    return preview


def chat_request(data):
    connection = PROFILES.resolve(data.get("model_id"))
    draft = SESSIONS.consume(data, connection.profile)
    return run_chat(draft, connection)


def start_chat(data):
    return start_analysis(data, PROFILES.resolve(data.get("model_id")), SESSIONS, JOBS)


def start_analysis(data, connection, sessions, jobs, **options):
    # Start, commit and delete all take the job lock before the session lock.
    with jobs.lock:
        draft = sessions.consume(data, connection.profile)
        try:
            def work(control):
                return run_chat(draft, connection, control, sessions=sessions, **options)
            return jobs.submit(work, conversation_id=draft["id"])
        except Exception:
            sessions.failed(draft)
            raise


def delete_conversation(data, *, sessions=None, jobs=None):
    sessions = sessions or SESSIONS
    jobs = jobs or JOBS
    with jobs.lock:
        result = sessions.end(data, delete=True)
        jobs.forget_conversation(data["conversation_id"])
        return result


def run_chat(draft, connection, control=None, *, sessions=None, client_factory=None, allow_web=True):
    sessions = sessions or SESSIONS
    client_factory = client_factory or connect
    try:
        client = client_factory(connection)

        def preview_web_client(_):
            selected = draft.get("web_connection")
            if selected is None:
                raise ModelError("网页工具配置已变更，请重新发送。")
            if not selected.profile.web:
                raise ModelError("请在模型配置里为网页工具选择一个支持联网的 Responses 模型。")
            return client if selected == connection else client_factory(selected)

        turn = analyze_chat({**draft["payload"], "consent": True, "analysis_mode": "model"}, lambda: client, preview_web_client,
                            previous=draft["previous"], prepared_content=draft["content"], allow_web=allow_web,
                            web_search=search_public_web if draft.get("web_connection") is None else None,
                            progress=control.progress if control else None)
        compose_answer(client, turn.message, turn.answer, turn.context,
                       progress=control.progress if control else None)
        # Context separation must not reset the conversation's monotonically increasing turn number.
        number = len(draft["state"]["turns"]) + 1
        turn.answer["turn"] = number
        turn.context["turn"] = number
        def save():
            if control:
                turn.answer["analysis_process"] = control.events()
            return sessions.append(draft, turn, connection.profile.label)
        return control.commit(save) if control else save()
    finally:
        sessions.failed(draft)


def confirm_request(data):
    if data.get("confirmed") is not True:
        raise ValueError("请先对照原材料，确认模型提取的条款。")
    return SESSIONS.review(data)


def model_connection(data, *, require_model=True):
    if data.get("id") == ENV_ID:
        return PROFILES.resolve(ENV_ID)
    return PROFILES.build(data, require_model=require_model)


def discover_models(data):
    return {"models": connect(model_connection(data, require_model=False)).list_models()}


POST_HANDLERS = {
    "/api/preview": preview_request,
    "/api/preview/cancel": lambda data: SESSIONS.cancel_preview(data.get("preview_id")),
    "/api/chat": chat_request,
    "/api/chat/start": start_chat,
    "/api/jobs/cancel": lambda data: JOBS.cancel(data.get("job_id")),
    "/api/confirm": confirm_request,
    "/api/conversations/save": lambda data: SESSIONS.save(data),
    "/api/conversations/end": lambda data: SESSIONS.end(data),
    "/api/conversations/delete": delete_conversation,
    "/api/models/save": lambda data: PROFILES.save(data),
    "/api/models/test": lambda data: test_connection(model_connection(data)),
    "/api/models/discover": discover_models,
    "/api/models/remove": lambda data: PROFILES.remove(data),
    "/api/models/web": lambda data: PROFILES.set_web(data),
}


class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def log_message(self, *args):
        # The local prototype needs no access log.
        pass

    def send_content(self, status, content_type, body, *, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if filename:
            self.send_header("Content-Disposition", "inline; filename*=UTF-8''" + quote(filename, safe=""))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, status, data):
        self.send_content(status, "application/json; charset=utf-8", json.dumps(data).encode())

    def local_origin(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        return host in {f"localhost:{port}", f"127.0.0.1:{port}"} and (origin is None or origin == f"http://{host}")

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path.startswith("/api/jobs/"):
            if not self.local_origin():
                self.send_json(403, {"error": "请在本机查看分析进度。"})
                return
            try:
                self.send_json(200, JOBS.read(path.removeprefix("/api/jobs/")))
            except HistoryError as error:
                self.send_json(error.status, {"error": str(error)})
            return
        if path == "/api/config":
            if not self.local_origin():
                self.send_json(403, {"error": "请在本机打开配置页面。"})
                return
            try:
                models = PROFILES.listing()
                self.send_json(200, {**capabilities(), **models, "model_configured": bool(models["default_model_id"])})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            return
        if path == HISTORY_PATH or path.startswith(HISTORY_PATH + "/"):
            self.get_history(path)
            return
        asset = ASSETS.get(path)
        if asset is None:
            self.send_json(404, {"error": "页面不存在。"})
            return
        name, content_type = asset
        self.send_content(200, content_type, (WEB / name).read_bytes())

    def get_history(self, path, sessions=None):
        sessions = sessions or SESSIONS
        if not self.local_origin():
            self.send_json(403, {"error": "请在本机打开历史会话。"})
            return
        chat = CHAT_PATH.fullmatch(path)
        attachment = FILE_PATH.fullmatch(path)
        try:
            if path == HISTORY_PATH:
                self.send_json(200, {"conversations": sessions.history.list()})
            elif chat:
                self.send_json(200, sessions.read(chat[1]))
            elif attachment:
                name, content_type, content = sessions.attachment(attachment[1], int(attachment[2]), int(attachment[3]))
                self.send_content(200, content_type, content, filename=name)
            else:
                self.send_json(404, {"error": "页面不存在。"})
        except HistoryError as error:
            self.send_json(error.status, {"error": str(error)})
        except sqlite3.Error:
            self.send_json(500, {"error": HISTORY_FAILURE})

    preview_limit = MAX_BODY

    def post_handler(self):
        return POST_HANDLERS.get(self.path)

    def do_POST(self):
        handler = self.post_handler()
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "无法读取请求长度。"})
            return
        limit = self.preview_limit if self.path == "/api/preview" else 24_000
        if not 0 < length <= limit:
            self.send_json(413, {"error": "提交内容过大或为空。"})
            return
        try:
            raw = self.rfile.read(length)
            # Drain bounded request bodies before returning errors. On Windows,
            # closing with unread data can reset TCP before the client receives the status.
            if not self.local_origin():
                self.send_json(403, {"error": "请在本机打开分析页面。"})
                return
            if handler is None:
                self.send_json(404, {"error": "页面不存在。"})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "请通过页面提交条款。"})
                return
            data = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TimeoutError):
            self.send_json(400, {"error": "无法读取请求内容。"})
            return
        if not isinstance(data, dict):
            self.send_json(400, {"error": "请通过页面提交条款。"})
            return
        try:
            result = handler(data)
        except (ModelError, HistoryError) as error:
            self.send_json(error.status, {"error": str(error)})
            return
        except sqlite3.Error:
            self.send_json(500, {"error": HISTORY_FAILURE})
            return
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, result)


class LocalServer(ThreadingHTTPServer):
    def service_actions(self):
        SESSIONS.reap()
        JOBS.reap()


def main():
    parser = argparse.ArgumentParser(description="在本机运行订阅有数。")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--ask-api-key", action="store_true", help="启动时输入 OpenAI API Key，输入不回显")
    args = parser.parse_args()
    if args.ask_api_key and not model_configured():
        key = getpass("OpenAI API Key: ").strip()
        if not key:
            parser.error("请输入 OpenAI API Key。")
        os.environ["OPENAI_API_KEY"] = key
    with LocalServer(("127.0.0.1", args.port), Handler) as server:
        HISTORY.initialize()
        print(f"订阅有数 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
