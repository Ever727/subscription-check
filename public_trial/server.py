"""Single-process WSGI entrypoint for unregistered, isolated public trials."""
from collections import Counter
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
import hmac
import ipaddress
import json
from pathlib import Path
import re
import secrets
from threading import Lock
import time
from urllib.parse import parse_qs, urlsplit

from app import CSP, _asset
from conversations import HistoryError
from model_api import ModelError
from trial_server import validate_origin
from .models import model_settings
from .service import Capacity, MIB, Visitor
from .usage import Usage

IDLE = 7200
MAX_REQUEST = 12 * MIB
EXPIRED = "本次试用已过期，请刷新页面重新开始。"
HEADERS = [("Cache-Control", "no-store"), ("Content-Security-Policy", CSP),
           ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
           ("Cross-Origin-Resource-Policy", "same-origin"), ("X-Frame-Options", "DENY")]


def number(env, key, default, minimum=0):
    value = int(env.get(key, default))
    if not minimum <= value <= 1_000_000:
        raise ValueError(f"请检查 {key} 的设置。")
    return value


def origin_for(env, port):
    explicit = env.get("PUBLIC_ORIGIN", "").strip()
    domain = env.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if explicit or domain:
        origin = explicit or "https://" + domain
        host = validate_origin(origin)
        if not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", host):
            raise ValueError("请检查试用域名。")
        return origin
    # A new Railway service may not have a domain yet. Allow only health
    # checks until the domain has been generated and the service redeployed.
    if env.get("RAILWAY_ENVIRONMENT_ID"):
        return None
    return f"http://127.0.0.1:{port}"


def _salt(path):
    if path == ":memory:":
        return secrets.token_bytes(32)
    # The daily IP limit survives a restart with the usage volume. This
    # secret is never used to open a visitor session or encrypt content.
    salt = Path(str(path) + ".salt")
    if not salt.exists():
        salt.touch(mode=0o600, exist_ok=False)
        salt.write_bytes(secrets.token_bytes(32))
    key = salt.read_bytes()
    if len(key) != 32:
        raise ValueError("请检查试用统计目录。")
    return key


def _body(environ, path):
    if environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json":
        raise HistoryError(415, "仅接受 JSON。")
    raw_size = environ.get("CONTENT_LENGTH", "")
    if not raw_size.isdigit() or len(raw_size) > 9:
        raise HistoryError(400, "请检查请求长度。")
    size = int(raw_size)
    if size > (MAX_REQUEST if path == "/api/preview" else 16 * 1024):
        raise HistoryError(413, "请求过大，请减少材料。")
    try:
        raw = environ["wsgi.input"].read(size)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or len(raw) != size:
            raise ValueError
        # Reject malformed Unicode and non-finite numbers before storing any fields.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        return data, size
    except (ValueError, RecursionError):
        raise HistoryError(400, "请求格式不正确。") from None


def _response(value):
    return "application/json; charset=utf-8", json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class PublicApp:
    def __init__(self, env, *, origin, clock=time.monotonic, transport=None):
        self.origin = origin
        self.host = urlsplit(origin).netloc if origin else None
        self.secure = bool(origin and origin.startswith("https://"))
        self.railway = bool(env.get("RAILWAY_ENVIRONMENT_ID"))
        self.clock, self.transport = clock, transport
        self.settings = model_settings(env)
        self.allow_web = env.get("PUBLIC_WEB", "true").lower() in ("true", "1")
        self.max_visitors = number(env, "PUBLIC_MAX_VISITORS", 150, 1)
        self.capacity = Capacity(number(env, "PUBLIC_CONCURRENCY", 3, 1),
                                 number(env, "PUBLIC_INPUT_MIB", 96, 12) * MIB)
        path = env.get("PUBLIC_USAGE_DB") or ":memory:"
        self.usage = Usage(path, hosted_daily=number(env, "PUBLIC_HOSTED_DAILY", 5),
                           personal_daily=number(env, "PUBLIC_PERSONAL_DAILY", 20),
                           site_daily=number(env, "PUBLIC_SITE_DAILY", 100),
                           ip_daily=number(env, "PUBLIC_IP_DAILY", 30))
        self.secret = _salt(path)
        self.lock = Lock()
        self.visitors = {}
        self.minute = None
        self.rates = Counter()
        self.prefix = "__Host-sub-" if self.secure else "sub-" + (self.host or "").split(":")[-1] + "-"

    def reap(self, *, shutdown=False):
        now = self.clock()
        with self.lock:
            expired, living = [], []
            for token, guest in list(self.visitors.items()):
                if shutdown or now - guest.touched >= IDLE:
                    expired.append(self.visitors.pop(token))
                else:
                    living.append(guest)
        for guest in expired:
            guest.close()
        for guest in living:
            with guest.lock:
                if not guest.closed:
                    guest.reap()
        self.usage.cleanup()

    def close(self):
        self.reap(shutdown=True)
        self.usage.close()

    def _hash(self, value):
        return hmac.digest(self.secret, value.encode(), "sha256").hex()

    def _ip(self, env):
        # Railway's edge sets X-Real-IP. Never trust an arbitrary X-Forwarded-For list.
        address = env.get("REMOTE_ADDR", "")
        if self.railway:
            address = env.get("HTTP_X_REAL_IP") or address
        try:
            return self._hash("ip:" + str(ipaddress.ip_address(address)))
        except ValueError:
            raise HistoryError(400, "请求来源无效。") from None

    def _rate(self, ip, kind, limit):
        minute = int(self.clock() // 60)
        with self.lock:
            if self.minute != minute:
                self.rates.clear()
                self.minute = minute
            key = (ip, kind)
            if len(self.rates) >= 8192 or self.rates[key] >= limit:
                raise HistoryError(429, "请求过于频繁，请稍后再试。")
            self.rates[key] += 1

    def _cookie(self, headers, name, value, age):
        flags = "; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.secure else "")
        headers.append(("Set-Cookie", f"{self.prefix}{name}={value}; Max-Age={age}{flags}"))

    def _visitor(self, env, headers, create, ip, *, renew=True):
        cookies = SimpleCookie()
        try:
            cookies.load(env.get("HTTP_COOKIE", ""))
        except CookieError:
            cookies.clear()
        token = cookies[self.prefix+"sid"].value if self.prefix+"sid" in cookies else ""
        now = self.clock()
        with self.lock:
            guest = self.visitors.get(token)
            if guest and now - guest.touched < IDLE:
                guest.touched = now
                if renew:
                    self._cookie(headers, "sid", token, IDLE)
                return token, guest
            expired = self.visitors.pop(token, None)
        if expired:
            expired.close()
        if not create:
            raise HistoryError(401, EXPIRED)
        self._rate(ip, "new-browser", 20)
        # A separate random quota marker grants no access to chats or keys.
        marker = cookies.get(self.prefix+"quota")
        marker = marker.value if marker else ""
        if not re.fullmatch(r"[0-9a-f]{48}", marker):
            marker = secrets.token_hex(24)
            self._cookie(headers, "quota", marker, 86400)
        with self.lock:
            if len(self.visitors) >= self.max_visitors:
                raise HistoryError(503, "试用名额暂时已满，请稍后再试。")
            token = secrets.token_urlsafe(32)
            guest = Visitor(self._hash("visitor:" + marker), self.settings, self.capacity,
                            clock=self.clock, allow_web=self.allow_web, transport=self.transport)
            self.visitors[token] = guest
        self._cookie(headers, "sid", token, IDLE)
        return token, guest

    def _config(self, guest, ip):
        return {**guest.config(), "quota": self.usage.quota(guest.visitor_id, ip)}

    def _get(self, guest, ip, path, query):
        if path == "/api/config":
            return self._config(guest, ip)
        if path == "/api/conversations":
            return guest.list()
        if path.startswith("/api/conversations/"):
            return guest.read(path.removeprefix("/api/conversations/"))
        if path.startswith("/api/jobs/"):
            return guest.jobs.read(path.removeprefix("/api/jobs/"))
        if path in ("/api/tasks", "/api/memory"):
            args = parse_qs(query, max_num_fields=2)
            sid = args.get("session", [""])[0]
            return guest.tasks(sid) if path == "/api/tasks" else guest.task_memory(sid, args.get("task", [""])[0])
        raise HistoryError(404, "试用入口不提供此操作。")

    def _post(self, guest, ip, path, data, size):
        if path == "/api/cloud/model":
            guest.select_model(data)
            return self._config(guest, ip)
        if path == "/api/cloud/feedback":
            turns = guest._get(data.get("id"))["turns"]
            turn = next((t for t in turns if t["number"] == data.get("turn")), None)
            if not turn:
                raise HistoryError(404, "找不到对应回答。")
            result = turn["result"]
            if data.get("solved") and (result.get("review", {}).get("decision") != "approve"
                                       or result.get("outcome") == "unavailable"
                                       or not (result.get("answer") or "").strip()):
                raise HistoryError(400, "本轮没有可用回答，只能反馈未解决。")
            return self.usage.feedback(guest.visitor_id, data)
        if path == "/api/preview":
            if not self.usage.quota(guest.visitor_id, ip)[guest.models.mode + "_left"]:
                raise HistoryError(429, "今日额度已用完，请切换模型或明天再试。")
            return guest.prepare(data, size)
        if path == "/api/start":
            return guest.launch(data, self.usage, ip)
        if path == "/api/new" and not data:
            return guest.new()
        if path == "/api/approve":
            return guest.jobs.decide(data.get("job_id"), data.get("approval_id"), data.get("allow"))
        if path == "/api/cancel":
            return guest.jobs.cancel(data.get("job_id"))
        if path == "/api/delete":
            return guest.end(data, delete=True)
        if path == "/api/discard":
            result = guest.discard(data)
            guest.reap()
            return result
        action = {"/api/end": guest.end, "/api/task/select": guest.select_task,
                  "/api/memory/change": guest.change_memory}.get(path)
        if action:
            return action(data)
        raise HistoryError(404, "试用入口不提供此操作。")

    def handle(self, env, headers):
        method, path = env["REQUEST_METHOD"], env["PATH_INFO"]
        if method == "GET" and path == "/healthz":
            return _response({"ok": True})
        if not self.host or env.get("HTTP_HOST") != self.host:
            raise HistoryError(403, "请从公开试用地址访问。")
        if method == "GET" and not path.startswith("/api/"):
            if path.lstrip("/") in ("trial.html", "trial.js"):
                raise HistoryError(404, "找不到该资源。")
            return _asset(path)
        if method not in ("GET", "POST"):
            raise HistoryError(405, "不支持该请求。")
        if (env.get("HTTP_ORIGIN", self.origin if method == "GET" else None) != self.origin
                or env.get("HTTP_SEC_FETCH_SITE", "none") not in ("same-origin", "none")):
            raise HistoryError(403, "请从试用页面操作。")
        ip = self._ip(env)
        self._rate(ip, "api", 900)
        if method == "POST":
            self._rate(ip, "write", 120)
            data, size = _body(env, path)
        clear = path == "/api/cloud/clear" and method == "POST"
        token, guest = self._visitor(env, headers, method == "GET" and path == "/api/config", ip, renew=not clear)
        if clear:
            with self.lock:
                self.visitors.pop(token, None)
            guest.close()
            self._cookie(headers, "sid", "", 0)
            return _response({"ok": True})
        if path == "/api/cloud/test" and method == "POST":
            self._rate(ip, "probe", 4)
            self.capacity.acquire()
            try:
                return _response(guest.models.action(path, data))
            finally:
                self.capacity.slots.release()
        with guest.lock:
            if guest.closed:
                raise HistoryError(401, EXPIRED)
            if method == "GET":
                value = self._get(guest, ip, path, env.get("QUERY_STRING", ""))
            else:
                value = self._post(guest, ip, path, data, size)
        return _response(value)

    def __call__(self, env, start_response):
        headers = list(HEADERS)
        status = 200
        try:
            kind, body = self.handle(env, headers)
        except (HistoryError, ModelError) as error:
            status = error.status
            kind, body = _response({"error": str(error)})
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
            status = 400
            message = str(error) if type(error) is ValueError else "请检查请求参数。"
            kind, body = _response({"error": message})
        except Exception:
            status = 500
            kind, body = _response({"error": "本轮请求未完成，请稍后重试。"})
        headers.extend([("Content-Type", kind), ("Content-Length", str(len(body)))])
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [body]
