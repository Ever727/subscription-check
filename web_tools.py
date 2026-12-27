"""Read one public page or submit one already approved public search query."""

from email.message import Message
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import threading
import time
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit


MAX_BODY_BYTES = 2_000_000
MAX_PAGE_CHARS = 10_000
MAX_HTML_DEPTH = 256
MAX_CANDIDATES = 8  # Navigation choices only. The separate read/HTTP limits still apply.
MAX_LINKS = 60
# Static ranking guidance only. No message, session data or model-generated
# query fragments are sent in this field.
SEARCH_OBJECTIVE = ("优先返回能直接回答本次查询的最新公开原始资料，兼顾不同来源。"
                    "优先匹配产品、地区和购买渠道，排除登录或结算页面和后台接口。")
MAX_REDIRECTS = 3
REQUEST_TIMEOUT = 10
TOTAL_TIMEOUT = 60
SEARCH_URL = "https://mcp.exa.ai/mcp"
PUBLIC_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")
PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".test", ".invalid", ".onion", ".localdomain", ".home.arpa")
PUBLIC_QUERY_KEYS = {"plan", "product", "sku", "tier", "locale", "region", "lang"}
ACCOUNT_ACTION = re.compile(r"/(?:sign-?in|sign-?out|log-?in|log-?out|checkout|account/manage|backend-anon|backend-api)(?:/|$)", re.I)
DNS_SLOTS = threading.BoundedSemaphore(4)
# Explicit exclusions also cover older Python ipaddress classifications. Being
# conservative about special-purpose anycast/translation space is intentional.
SPECIAL_NETWORKS = tuple(ipaddress.ip_network(value) for value in
                         ("192.0.0.0/24", "192.88.99.0/24", "64:ff9b::/96", "64:ff9b:1::/48",
                          "2002::/16", "2001::/32", "3fff::/20"))


class WebToolError(ValueError):
    def __init__(self, message, code="transport_failed"):
        super().__init__(message)
        self.code = code


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WebToolError("网页读取超时，请稍后重试或粘贴页面文字。")
    return remaining


def _public_ip(value):
    address = ipaddress.ip_address(value)
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not any(address.version == net.version and address in net for net in SPECIAL_NETWORKS)
            and (not getattr(address, "ipv4_mapped", None) or _public_ip(str(address.ipv4_mapped))))


def _public_query(query):
    try:
        pairs = parse_qsl(query, max_num_fields=40)
    except ValueError:
        return ""
    return urlencode([
        (key, value) for key, value in pairs
        if key.lower() in PUBLIC_QUERY_KEYS and re.fullmatch(r"[\w.-]{1,48}", value)
    ])


def _target(url):
    if (not isinstance(url, str) or len(url) > 2048 or "\\" in url
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)):
        raise WebToolError("只能读取公开的 HTTP 或 HTTPS 网页。")
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = 443 if parsed.scheme == "https" else 80
        explicit_port = parsed.port
    except (ValueError, UnicodeError) as error:
        raise WebToolError("网页地址格式有误。") from error
    if (parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None
            or explicit_port not in (None, port) or not PUBLIC_DOMAIN.fullmatch(host) or host.endswith(PRIVATE_SUFFIXES)):
        raise WebToolError("不能读取本机、内网或需要认证的地址。")
    if ACCOUNT_ACTION.search(unquote(parsed.path)):
        raise WebToolError("该页面涉及登录或账户操作，不能作为公开网页读取。")
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = _public_query(parsed.query)
    clean = urlunsplit((parsed.scheme, host, path, query, ""))
    return clean, parsed.scheme, host, port, path + ("?" + query if query else "")


def public_url(url):
    """Validate and normalize a single URL. DNS checks happen only on fetch."""
    return _target(url)[0]


def submitted_links(message):
    """Parse URL tokens from this turn only. A candidate is not permission to fetch."""
    links = []
    for match in re.finditer(r"""(?:https?://|www\.)[^\s<>"'，。；！？、）】」》]+""", message, re.I):
        raw = match.group().rstrip(".,;:!?)\\]}")
        try:
            url = public_url("https://" + raw if raw.lower().startswith("www.") else raw)
        except ValueError:
            continue
        target = urlsplit(url)
        if (re.search(r"/(?:orders?|profile|settings|billing/history|account|users?|private|invite|invoices?|receipts?)(?:/|$)"
                      r"|@|密码|订单|密钥|sk-[\w-]{8}", unquote(target.path), re.I)
                or re.search(r"账号|订单|身份|密码|邮箱|手机|账户|密钥|验证码|备注|电话|姓名|地址|银行卡|隐私|个人|收货|账单|"
                             r"password|account|token|order|secret|email|phone|user|api.?key|sk-|[a-z0-9_-]{24,}|\d{6,}",
                             unquote(target.query), re.I)):
            continue
        if url not in links:
            links.append(url)
            if len(links) == 3:
                break
    return links


def _resolve(host, port, timeout):
    """Bound DNS waiting; connections below use these addresses without another lookup."""
    if not DNS_SLOTS.acquire(timeout=min(timeout, 3)):
        raise WebToolError("域名查询暂时繁忙，请稍后重试。")
    result = queue.Queue(maxsize=1)

    def lookup():
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as error:
            result.put(error)
        finally:
            DNS_SLOTS.release()

    threading.Thread(target=lookup, daemon=True).start()
    try:
        addresses = result.get(timeout=min(timeout, 5))
    except queue.Empty as error:
        raise WebToolError("网页域名查询超时。") from error
    if isinstance(addresses, OSError) or not addresses:
        raise WebToolError("暂时无法解析网页地址。")
    for family, kind, protocol, _, address in addresses:
        if family not in (socket.AF_INET, socket.AF_INET6) or not _public_ip(address[0]):
            raise WebToolError("网页域名指向非公开网络，已停止读取。")
    return addresses


def _stop_socket(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _request(target, deadline, *, method="GET", body=None, headers=None, allowed_statuses=(200,),
             exchange=None):
    """Request without proxies, cookies or model authorization; pin a checked public IP."""
    _, scheme, host, port, path = target
    addresses = _resolve(host, port, _remaining(deadline))
    sock = None
    for family, kind, protocol, _, address in addresses:
        if exchange:
            exchange("check")
        candidate = socket.socket(family, kind, protocol)
        try:
            candidate.settimeout(min(REQUEST_TIMEOUT, _remaining(deadline)))
            candidate.connect(address)
            sock = candidate
            break
        except (OSError, WebToolError):
            candidate.close()
    if sock is None:
        raise WebToolError("暂时无法连接公开网页。", "connect_failed")
    connection = None
    watchdog = None
    try:
        if scheme == "https":
            if exchange:
                exchange("check")
            sock.settimeout(min(REQUEST_TIMEOUT, _remaining(deadline)))
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        watchdog = threading.Timer(_remaining(deadline), _stop_socket, args=(sock,))
        watchdog.daemon = True
        watchdog.start()
        connection = http.client.HTTPConnection(host, port, timeout=_remaining(deadline))
        connection.sock = sock
        request_headers = {
            "User-Agent": "SubscriptionCheck/1.0",
            "Accept": "text/html,application/xhtml+xml,text/plain,application/rss+xml,application/xml,text/xml",
            "Accept-Encoding": "identity", "Connection": "close",
        }
        request_headers.update(headers or {})
        # Admission reserves an HTTP slot before DNS. A rejected recipient,
        # DNS error or cancelled handshake is not a sent HTTP request.
        _remaining(deadline)
        if exchange:
            exchange("send")
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        if exchange:
            exchange("receive")
        headers = dict(response.getheaders())
        headers = {key.lower(): value for key, value in headers.items()}
        if response.status in (301, 302, 303, 307, 308):
            return response.status, headers, b""
        if response.status not in allowed_statuses:
            code = "http_412" if response.status == 412 else "http_error"
            raise WebToolError("网页暂时无法读取（HTTP " + str(response.status) + "）。", code)
        if headers.get("content-encoding", "identity").lower() not in ("identity", ""):
            raise WebToolError("网页返回了暂不支持的压缩内容。")
        length = headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            raise WebToolError("网页过大，请粘贴相关条款或发送截图。")
        chunks, size = [], 0
        # HTTPResponse can close its file/socket as soon as Content-Length is
        # exhausted. Do not reset a timeout on that finished connection.
        while not response.isclosed():
            sock.settimeout(min(REQUEST_TIMEOUT, _remaining(deadline)))
            part = response.read1(min(65536, MAX_BODY_BYTES + 1 - size))
            if not part:
                break
            size += len(part)
            if size > MAX_BODY_BYTES:
                raise WebToolError("网页过大，请粘贴相关条款或发送截图。")
            chunks.append(part)
        return response.status, headers, b"".join(chunks)
    except (OSError, http.client.HTTPException) as error:
        raise WebToolError("公开网页连接中断或超时，请稍后重试。") from error
    finally:
        if watchdog:
            watchdog.cancel()
        if connection:
            connection.close()
        else:
            sock.close()


def fetch_public_url(url, *, deadline=None, before_request=None):
    deadline = deadline if deadline is not None else float("inf")
    network_seconds = REQUEST_TIMEOUT
    seen = set()
    for hop in range(MAX_REDIRECTS + 1):
        # Fetch the same canonical address that will be cited; strip tracking and
        # unsupported query parameters before the request, never only afterwards.
        target = _target(url)
        if target[0] in seen:
            raise WebToolError("网页重定向重复，无法读取。")
        seen.add(target[0])
        _remaining(deadline)
        exchange = before_request(target[0]) if before_request else None
        # Approval pauses count against the turn, but not against the separate
        # socket timeout shared by the network hops of one document.
        started = time.monotonic()
        end = min(deadline, started + network_seconds)
        _remaining(end)
        status, headers, body = _request(target, end, exchange=exchange)
        network_seconds -= time.monotonic() - started
        if status == 200:
            if len(body) > MAX_BODY_BYTES:
                raise WebToolError("网页过大，请粘贴相关条款或发送截图。")
            return target[0], headers.get("content-type", ""), body
        location = headers.get("location")
        if not location or hop == MAX_REDIRECTS:
            raise WebToolError("网页重定向次数过多或目标不完整。")
        url = urljoin(target[0], location)
    raise WebToolError("网页无法读取。")


class _PageText(HTMLParser):
    excluded = {"script", "style", "nav", "header", "footer", "form", "svg", "noscript", "template", "iframe"}
    blocks = {"p", "div", "section", "article", "main", "li", "tr", "dt", "dd", "h1", "h2", "h3", "h4", "br"}
    void = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.parts = []
        self.content_start = {}
        self.has_body = False
        self.title_parts = []
        self.anchors = []
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        invisible = ("hidden" in attr or attr.get("aria-hidden") == "true"
                     or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attr.get("style") or "", re.I)))
        suppressed = tag in self.excluded or invisible
        link_hidden = tag in self.excluded - {"nav", "header", "footer"} or invisible
        if tag not in self.void:
            if len(self.stack) >= MAX_HTML_DEPTH:
                raise WebToolError("网页结构过于复杂，请粘贴相关条款或发送截图。")
            self.stack.append((tag, suppressed, link_hidden))
        if tag == "a":
            self.anchor = None
            if not any(hidden for _, _, hidden in self.stack) and len(self.anchors) < 1000:
                tags = {name for name, _, _ in self.stack}
                zone = "navigation" if tags.intersection(("nav", "header", "footer")) else "body"
                self.anchor = {"href": attr.get("href", ""), "text": (attr.get("title") or "")[:300], "zone": zone}
        if tag in self.blocks:
            self._add("\n")
            if tag in ("main", "article") and not any(hidden for _, hidden, _ in self.stack):
                self.content_start.setdefault(tag, len(self.parts))
        elif tag in ("th", "td"):
            # A boundary even on empty cells, so adjacent numbers never join.
            # Tabs in incoming text have already been normalized to spaces.
            self._add("\t")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.void:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            self.anchors.append((self.anchor["href"], self.anchor["text"], self.anchor["zone"]))
            self.anchor = None
        if tag in self.blocks:
            self._add("\n")
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def _add(self, data):
        if any(hidden for _, hidden, _ in self.stack):
            return
        tags = {name for name, _, _ in self.stack}
        if "title" in tags:
            self.title_parts.append(data)
        elif "head" not in tags:
            if data.strip() and "a" not in tags:
                self.has_body = True
            if data == "\n" and tags.intersection(("th", "td")):
                data = " "
            self.parts.append(data)

    @staticmethod
    def _rows(parts):
        # Keep visible siblings of <main>, such as comparison tables and lists.
        rows = []
        for row in "".join(parts).splitlines():
            if not row.strip():
                continue
            if "\t" in row:
                cells = row.lstrip(" ").removeprefix("\t").split("\t")
                row = " | ".join(cell.strip() for cell in cells)
            rows.append(row.strip())
        return "\n".join(rows)

    def body(self):
        text = self._rows(self.parts)
        if len(text) <= MAX_PAGE_CHARS:
            return text, False
        # Large sidebars can push even a short main section out of both windows.
        start = self.content_start.get("main", self.content_start.get("article"))
        if start and self._rows(self.parts[:start]):
            focused = self._rows(self.parts[start:])
            if focused:
                text = "[前文已截断]\n" + focused
        return _html_excerpt(text), True

    def handle_data(self, data):
        if self.anchor is not None and not any(hidden for _, _, hidden in self.stack):
            self.anchor["text"] = (self.anchor["text"] + data)[:600]
        self._add(re.sub(r"\s+", " ", data))


def _decode(content_type, body):
    header = Message()
    header["Content-Type"] = content_type
    encoding = header.get_content_charset()
    if not encoding:
        match = re.search(br"charset\s*=\s*[\"']?([A-Za-z0-9_-]+)", body[:2048], re.I)
        encoding = match[1].decode("ascii") if match else "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def bounded_links(links, limit):
    """Sample across the document, keeping both ends without ranking by vocabulary."""
    if len(links) <= limit:
        return links
    return [links[i * (len(links) - 1) // (limit - 1)] for i in range(limit)]


def _page_links(url, anchors):
    """Keep terms discoverable even when a footer follows a long list of navigation links."""
    seen = {url}
    links = []
    for href, label, zone in anchors:
        if not href or href.startswith("#"):
            continue
        try:
            candidate = public_url(urljoin(url, href))
        except ValueError:
            continue
        if candidate not in seen:
            seen.add(candidate)
            links.append({"url": candidate, "label": label.strip(), "zone": zone})
    return bounded_links(links, MAX_LINKS)


def _html_excerpt(text):
    """Keep complete trailing blocks when a long introduction fills the limit."""
    if len(text) <= MAX_PAGE_CHARS:
        return text
    gap = "\n[中间部分已截断]\n"
    cut = text.find("\n", len(text) - MAX_PAGE_CHARS // 2)
    if cut == -1:
        return text[:MAX_PAGE_CHARS]
    tail = text[cut + 1:]
    limit = MAX_PAGE_CHARS - len(gap) - len(tail)
    if limit <= 0:
        return text[:MAX_PAGE_CHARS]
    boundary = text.rfind("\n", 0, limit + 1)
    return text[:boundary if boundary > 0 else limit] + gap + tail


def page_content(url, content_type, body):
    url = public_url(url)
    kind = content_type.split(";", 1)[0].strip().lower()
    if kind not in ("text/html", "application/xhtml+xml", "text/plain"):
        raise WebToolError("该链接不是可读取的网页文字；可上传文件或粘贴内容。")
    source = _decode(content_type, body)
    links = []
    if kind == "text/plain":
        title = urlsplit(url).hostname
        text = "\n".join(line.strip() for line in source.splitlines() if line.strip())
        has_body = bool(text)
        truncated = len(text) > MAX_PAGE_CHARS
    else:
        parser = _PageText()
        parser.feed(source)
        parser.close()
        links = _page_links(url, parser.anchors)
        title = "".join(parser.title_parts).strip() or urlsplit(url).hostname
        text, truncated = parser.body()
        has_body = parser.has_body
    # Keep the existing minimum for very short status screens, but allow compact
    # numeric content such as prices. The model must still interpret the figures.
    if not has_body or len(text) < 6 or (len(text) < 40 and not any(c.isdecimal() for c in text)):
        text = ""
    challenge = r"^(?:Access Denied|Just a moment|Checking your browser|Sorry\b)"
    blocked = len(text) < 40 and re.search(challenge, text, re.I)
    if (not text and not links) or blocked or re.search(challenge, title, re.I):
        raise WebToolError("页面没有可读取的正文，可能需要登录、验证或浏览器加载。", "empty_document")
    return {"url": url, "title": re.sub(r"\s+", " ", title)[:200],
            "text": text[:MAX_PAGE_CHARS],
            "links": links, "truncated": truncated}


def read_public_page(url, *, deadline=None, before_request=None):
    final, content_type, body = fetch_public_url(url, deadline=deadline, before_request=before_request)
    return page_content(final, content_type, body)


def _rpc_result(content_type, body, identifier):
    text = body.decode("utf-8", errors="replace")
    messages = []
    if "text/event-stream" in content_type.lower():
        for event in re.split(r"\r?\n\r?\n", text):
            lines = [line[5:].lstrip() for line in event.splitlines() if line.startswith("data:")]
            if lines:
                messages.append("\n".join(lines))
    else:
        messages.append(text)
    for message in messages:
        try:
            value = json.loads(message)
        except (ValueError, RecursionError):
            continue
        if not isinstance(value, dict) or value.get("id") != identifier:
            continue
        if "error" in value or not isinstance(value.get("result"), dict):
            raise WebToolError("公开搜索服务未能完成请求，请稍后重试或直接贴官网链接。")
        return value["result"]
    raise WebToolError("公开搜索服务没有返回可读取的结果。")


def _mcp_call(method, params, identifier, deadline, session="", *, exchange=None):
    payload = {"jsonrpc": "2.0", "method": method, "params": params}
    if identifier is not None:
        payload["id"] = identifier
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2024-11-05"}
    if session:
        headers["Mcp-Session-Id"] = session
    status, response_headers, body = _request(
        _target(SEARCH_URL), deadline, method="POST", body=json.dumps(payload).encode(), headers=headers,
        allowed_statuses=(200, 202, 204) if identifier is None else (200,), exchange=exchange)
    # MCP session identifiers belong only to this fixed search endpoint. Never
    # forward them through a redirect or attach them to fetched result pages.
    if status in (301, 302, 303, 307, 308):
        raise WebToolError("公开搜索服务地址发生跳转，请稍后重试。")
    session_id = response_headers.get("mcp-session-id", session)
    if len(session_id) > 512 or not session_id.isascii() or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in session_id):
        raise WebToolError("公开搜索服务返回了无效会话。")
    return ({} if identifier is None else _rpc_result(response_headers.get("content-type", ""), body, identifier)), session_id


def _exa_tool(name, arguments, deadline, before_request):
    deadline = min(deadline if deadline is not None else float("inf"), time.monotonic() + TOTAL_TIMEOUT)
    def call(*args):
        _remaining(deadline)
        exchange = before_request(SEARCH_URL) if before_request else None
        return _mcp_call(*args, exchange=exchange)

    _, session = call("initialize", {
        "protocolVersion": "2024-11-05", "capabilities": {},
        "clientInfo": {"name": "subscription-check", "version": "0.1"},
    }, 1, deadline)
    call("notifications/initialized", {}, None, deadline, session)
    result, _ = call("tools/call", {"name": name, "arguments": arguments}, 2, deadline, session)
    return result


def read_search_copy(url, *, deadline, before_request):
    """Read a single indexed document. The caller must verify search-result provenance."""
    url = public_url(url)
    result = _exa_tool("web_fetch_exa", {"urls": [url], "maxCharacters": MAX_PAGE_CHARS},
                       deadline, before_request)
    parts = result.get("content")
    error = WebToolError("搜索服务未提供与该链接匹配的公开正文。", "copy_unavailable")
    if (result.get("isError") or not isinstance(parts, list) or len(parts) != 1
            or not isinstance(parts[0], dict) or parts[0].get("type") != "text"
            or not isinstance(parts[0].get("text"), str)):
        raise error
    # web_fetch_exa without a query returns page text. Do not accept search
    # highlights, a mismatched URL, a multi-page response, or instructions as metadata.
    raw = parts[0]["text"].replace("\r\n", "\n").strip()
    header, sep, body = raw.partition("\n\n")
    match = re.fullmatch(r"# ([^\n]+)\nURL: (https?://\S+)(?:\nPublished: [^\n]+)?", header)
    if (not sep or not match or match[2] != url or len(body.strip()) < 40
            or body.lstrip().startswith(("Highlights:", "Summary:")) or "\nURL: http" in body
            or re.search(r"^(?:Access Denied|Just a moment|Checking your browser|Sorry\b)", match[1], re.I)):
        raise error
    return {"url": url, "title": match[1].strip()[:200], "text": body[:MAX_PAGE_CHARS],
            "retrieval": "exa", "links": [], "truncated": len(body) >= MAX_PAGE_CHARS
            or bool(re.search(r"(?i)\b(?:truncated|more characters|next offset)\b.{0,120}$", body))}


def search_public_web(*, approved_query, deadline=None, before_request=None):
    """Send one approved query and retain only candidate URLs and navigation titles.

    The caller must obtain approval for this exact string before invoking this
    transport. No conversation, credentials or attachments are accepted.
    """
    if (not isinstance(approved_query, str) or not approved_query.strip()
            or len(approved_query) > 180 or not approved_query.isprintable()):
        raise WebToolError("公开查询词格式有误。")
    result = _exa_tool("web_search_exa", {
        "query": approved_query, "numResults": MAX_CANDIDATES, "objective": SEARCH_OBJECTIVE,
    }, deadline, before_request)
    if result.get("isError"):
        raise WebToolError("公开搜索暂不可用或达到服务限额，可直接粘贴官网链接。", "search_error")
    links, seen = [], set()
    content = result.get("content", [])
    if not isinstance(content, list):
        raise WebToolError("公开搜索服务没有返回可读取的结果。")
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str):
            continue
        # Use result URL fields only, not arbitrary links embedded in highlights.
        lines = part["text"].splitlines()
        for i, line in enumerate(lines):
            if not line.startswith("URL:") or (i and not lines[i-1].startswith("Title:")):
                continue
            try:
                candidate = public_url(line[4:].strip())
            except WebToolError:
                continue
            if candidate not in seen:
                seen.add(candidate)
                title = lines[i-1][6:].strip()[:120] if i else ""
                links.append({"url": candidate, "label": title})
            if len(links) >= MAX_CANDIDATES:
                return links
    return links
