"""Local, single-user HTTP entrypoint for the subscription assistant."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from conversations import HistoryError
from materials import MAX_TOTAL_SIZE
from model_api import ModelError
from storage.v3 import V3Service

ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
PDF_ROOT = ROOT / "node_modules" / "pdfjs-dist"
MAX_BODY = 4 * ((MAX_TOTAL_SIZE + 2) // 3) + 256 * 1024
TYPES = {".json": "application/json; charset=utf-8", ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
         ".bcmap": "application/octet-stream", ".pfb": "application/octet-stream",
         ".ttf": "font/ttf", ".wasm": "application/wasm"}
CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
       "img-src 'self' data: blob:; worker-src 'self' blob:; font-src 'self' blob: data:; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _asset(path):
    missing = HistoryError(404, "找不到该资源。")
    root = WEB_ROOT.resolve()
    name = path.lstrip("/") or "index.html"
    if name.startswith("vendor/pdfjs/"):
        root = PDF_ROOT.resolve()
        name = name[len("vendor/pdfjs/"):]
        if name not in ("legacy/build/pdf.mjs", "legacy/build/pdf.worker.mjs") and \
                not name.startswith(("standard_fonts/", "cmaps/", "wasm/")):
            raise missing
    if any(c in name for c in ("%", "\\", ":", "\x00")) or any(s.startswith(".") for s in name.split("/")):
        raise missing
    asset = (root / name).resolve()
    if root not in asset.parents or asset.suffix not in TYPES or not asset.is_file():
        raise missing
    return TYPES[asset.suffix], asset.read_bytes()


class Handler(BaseHTTPRequestHandler):
    server_version = "SubscriptionCheck"
    sys_version = ""
    timeout = 20

    def log_message(self, *args):
        # Requests can contain private session and job identifiers.
        pass

    def _check_origin(self):
        host = self.headers.get("Host", "")
        port = self.server.server_port
        if (host not in (f"127.0.0.1:{port}", f"localhost:{port}") or
                len(self.headers.get_all("Host", [])) != 1 or
                self.headers.get_all("Origin", []) not in ([], ["http://" + host]) or
                self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")):
            raise HistoryError(403, "请从本机页面访问。")

    def _send(self, status, content_type, content):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        try:
            self.wfile.write(content)
        except (ConnectionError, TimeoutError):
            pass

    def _json(self, status, value):
        body = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        self._send(status, "application/json; charset=utf-8", body)

    def _body(self):
        if self.headers.get("Transfer-Encoding"):
            raise HistoryError(415, "仅接受 JSON 请求。")
        size = self.headers.get("Content-Length", "")
        if not size.isdigit() or len(size) > 9 or len(self.headers.get_all("Content-Length", [])) != 1:
            raise HistoryError(400, "请检查请求长度。")
        if int(size) > MAX_BODY:
            raise HistoryError(413, "本轮材料过大，请减少附件。")
        # Windows can reset the connection instead of delivering the 4xx
        # response if the request body is left unread. Validate before parsing.
        raw = self.rfile.read(int(size))
        self._check_origin()
        if self.headers.get_content_type() != "application/json":
            raise HistoryError(415, "仅接受 JSON 请求。")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise HistoryError(400, "请求格式不正确。") from None
        if not isinstance(data, dict):
            raise HistoryError(400, "请求格式不正确。")
        return data

    def _service(self):
        return self.server.service

    def _api(self, path):
        service = self._service()
        if self.command == "GET":
            if path in ("/api/tasks", "/api/memory"):
                query = parse_qs(urlsplit(self.path).query, max_num_fields=2)
                sid = query.get("session", [""])[0]
                if path == "/api/tasks":
                    return service.tasks(sid)
                return service.task_memory(sid, query.get("task", [""])[0])
            if path == "/api/config":
                return service.config()
            if path == "/api/conversations":
                return service.list()
            if path.startswith("/api/conversations/"):
                return service.read(path.removeprefix("/api/conversations/"))
            if path.startswith("/api/jobs/"):
                service.reap()
                return service.jobs.read(path.removeprefix("/api/jobs/"))
        else:
            data = self._body()
            if path.startswith("/api/models/"):
                return service.model_action(path, data)
            actions = {"/api/new": lambda: service.new(temporary=data["temporary"]) if "temporary" in data else service.new(),
                       "/api/task/select": lambda: service.select_task(data),
                       "/api/memory/change": lambda: service.change_memory(data),
                       "/api/key": lambda: service.set_key(data.get("key")),
                       "/api/save": lambda: service.save(data),
                       "/api/delete": lambda: service.end(data, delete=True),
                       "/api/end": lambda: service.end(data),
                       "/api/preview": lambda: service.preview(data),
                       "/api/discard": lambda: service.discard(data),
                       "/api/start": lambda: service.start(data),
                       "/api/cancel": lambda: service.jobs.cancel(data.get("job_id")),
                       "/api/approve": lambda: service.jobs.decide(
                           data.get("job_id"), data.get("approval_id"), data.get("allow"))}
            if path in actions:
                return actions[path]()
        raise HistoryError(404, "没有该接口。")

    def _handle(self):
        try:
            if self.command == "GET":
                self._check_origin()
            path = urlsplit(self.path).path
            if self.command == "GET" and not path.startswith("/api/"):
                self._send(200, *_asset(path))
            else:
                self._json(200, self._api(path))
        except (HistoryError, ModelError) as error:
            self._json(error.status, {"error": str(error)})
        except (UnicodeError, RecursionError, json.JSONDecodeError):
            self._json(400, {"error": "请求编码或内容无效。"})
        except ValueError as error:
            self._json(400, {"error": str(error)})
        except Exception:
            self._json(500, {"error": "本机服务未能完成请求，请稍后重试。"})

    do_GET = do_POST = _handle


class LocalServer(ThreadingHTTPServer):
    def __init__(self, service, port=8765):
        self.service = service
        super().__init__(("127.0.0.1", port), Handler)

    def service_actions(self):
        self.service.reap()


def main():
    parser = argparse.ArgumentParser(description="订阅有数本机服务")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "private-data")
    parser.add_argument("--demo", action="store_true", help="仅本地演练，禁用真实模型和联网")
    # Existing launchers can keep passing --v3.
    parser.add_argument("--v3", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--provider", choices=("deepseek", "paratera"), default=None,
                        help="指定内置模型服务，默认优先使用可用的本机配置")
    args = parser.parse_args()
    provider = args.provider or "deepseek"
    key = "" if args.demo else os.environ.get("SUBSCRIPTION_MODEL_" + provider.upper(), "")
    service = V3Service(args.data_dir, demo_only=args.demo, key=key, provider=provider,
                        prefer_saved=args.provider is None)
    with LocalServer(service, args.port) as server:
        print(f"订阅有数 V3 · http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
