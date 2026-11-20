"""Run the local prototype with Python's standard library."""

import argparse
import json
import os
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import capabilities, confirm_estimate
from chat_agent import CONTEXT_LIMIT, analyze_chat
from materials import MAX_TOTAL_SIZE
from model_api import ModelError, connect, model_configured, test_connection
from model_profiles import ENV_ID, ProfileStore


WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/models.js": ("models.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/examples.json": ("examples.json", "application/json; charset=utf-8"),
}
MAX_BODY = 4 * ((MAX_TOTAL_SIZE + 2) // 3) + CONTEXT_LIMIT + 180_000
PROFILES = ProfileStore(WEB.parent / "private-data" / "model-profiles.json")


def web_client(current):
    configured = PROFILES.listing()["web_model_id"]
    client = connect(PROFILES.resolve(configured)) if configured and configured != current.profile.id else current
    if not client.profile.web:
        raise ModelError("请在模型配置里为网页工具选择一个支持联网的 Responses 模型。")
    return client


def chat_request(data):
    return analyze_chat(data, lambda: connect(PROFILES.resolve(data.get("model_id"))), web_client)


def model_connection(data, *, require_model=True):
    if data.get("id") == ENV_ID:
        return PROFILES.resolve(ENV_ID)
    return PROFILES.build(data, require_model=require_model)


def discover_models(data):
    return {"models": connect(model_connection(data, require_model=False)).list_models()}


POST_HANDLERS = {
    "/api/chat": chat_request,
    "/api/confirm": confirm_estimate,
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

    def send_content(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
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
        asset = ASSETS.get(path)
        if asset is None:
            self.send_json(404, {"error": "页面不存在。"})
            return
        name, content_type = asset
        self.send_content(200, content_type, (WEB / name).read_bytes())

    def do_POST(self):
        handler = POST_HANDLERS.get(self.path)
        if handler is None:
            self.send_json(404, {"error": "页面不存在。"})
            return
        if not self.local_origin():
            self.send_json(403, {"error": "请在本机打开分析页面。"})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "请通过页面提交条款。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "无法读取请求长度。"})
            return
        limit = MAX_BODY if self.path == "/api/chat" else 24_000
        if not 0 < length <= limit:
            self.send_json(413, {"error": "提交内容过大或为空。"})
            return
        try:
            data = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TimeoutError):
            self.send_json(400, {"error": "无法读取请求内容。"})
            return
        if not isinstance(data, dict):
            self.send_json(400, {"error": "请通过页面提交条款。"})
            return
        try:
            result = handler(data)
        except ModelError as error:
            self.send_json(error.status, {"error": str(error)})
            return
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, result)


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
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"订阅有数 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
