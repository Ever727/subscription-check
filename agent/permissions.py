"""Scoped web capability. Model-controlled text never becomes a URL or a search query."""
import re
from urllib.parse import urlsplit

import web_tools
from analysis_jobs import Cancelled
from web_scope import mismatch_reason, requested_region

# Public aliases are deliberately finite. Arbitrary, user-specified topics keep
# their exact wording. New topics come from this vocabulary and need approval.
ALIASES = {"香港": "Hong Kong", "中国香港": "Hong Kong", "美国": "United States",
           "取消": "cancel", "取消订阅": "cancel subscription", "试用": "trial",
           "自动续费": "auto renewal", "续费": "renewal", "退款": "refund",
           "权益": "benefits", "价格": "price", "计费": "billing",
           "费用": "cost", "退出": "cancellation", "歌单": "playlist",
           "官网": "official", "付款渠道": "payment provider", "最低期限": "minimum term"}


class Denied(ValueError):
    """A local explanation and stable diagnostic. Never include raw input."""
    def __init__(self, message, code="scope"):
        super().__init__(message)
        self.code = code


def public_term(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w .+()（）/&-]{1,48}", value) or not value.strip():
        raise Denied("仅允许简短、已确认的公开字段。")
    if re.search(r"\d{7}|(?:订单|账号|账户号|密码|密钥)|sk-[A-Za-z0-9]{8}", value, re.I):
        raise Denied("请移除账号、订单号和敏感信息。")
    return value.strip()


class Access:
    """Authority, query ledger and metering for one turn only."""

    def __init__(self, scope, guard, approve, budget, transport=web_tools):
        self.enabled = scope.get("web") is True
        self.guard, self.approve, self.budget = guard, approve, budget
        self.transport = transport
        self.controlled = getattr(transport, "controlled", False) is True
        self.domains = {v.lower().rstrip(".").encode("idna").decode("ascii")
                        for v in scope.get("domains", [])} if self.enabled else set()
        self.terms = {}
        self.denied, self.queries = {}, set()
        self.counts = {"search": 0, "read": 0, "http": 0}
        self.http_sent = self.http_received = 0
        self.emit = lambda event, **fields: None
        self.links = {}
        self.seen = set()
        # Only exact URLs that this search service itself returned are eligible.
        self.search_urls = set()
        self.copy_attempted = False
        self.auto = self.enabled and scope.get("auto") is True
        self.seeds = []
        self.filters = {"channel": scope.get("channel"),
                        "region": requested_region("", scope.get("region", ""))}
        if self.enabled:
            for name in ("service", "region", "channel", "plan"):
                if scope.get(name):
                    self.terms[name] = public_term(scope[name])
            for i, item in enumerate(scope.get("topics", [])):
                self.terms[f"topic{i+1}"] = public_term(item)
            self.seeds = self._links((url for url in scope.get("seed_links", [])
                                      if urlsplit(url).hostname in self.domains), limit=3)

    @staticmethod
    def _topic(value):
        # Language changes and known aliases must not bypass a refusal.
        return ALIASES.get(value, value).casefold()

    def extra_topics(self):
        if not self.enabled or not self.terms or not callable(self.approve):
            return []
        known = {self._topic(value) for value in self.terms.values()}
        return sorted(t for t in ALIASES if self._topic(t) not in known
                      and ("query", self._topic(t)) not in self.denied)

    def http_cost(self, name):
        """Minimum for a successful real action. Redirects are charged as encountered."""
        if self.controlled:
            return 0
        return {"search_web": 3, "request_search": 3, "read_webpage": 1}.get(name, 0)

    def _limits(self, action, http):
        if not self.enabled or not self.terms:
            raise Denied("本轮未授权联网，请使用已有材料。", "approval_unavailable")
        plan = self.budget.assess("approval")
        if (not plan["allowed"] or self.counts["http"] + http > 12
                or (action and self.counts[action] >= {"search": 2, "read": 4}[action])):
            raise Denied("剩余额度不足，改用已取得的材料。", "budget_exhausted")
        return plan["deadline"]

    def _check_extension(self, key):
        if key in self.denied:
            raise Denied("本轮不能再次申请该范围。请改用其他已获授权的资料。", self.denied[key])
        if not callable(self.approve):
            raise Denied("本轮无法新增授权，请使用原范围。", "approval_unavailable")

    def _consent(self, key, value, reason):
        self._check_extension(key)
        self.guard()
        try:
            try:
                allowed = self.approve({"kind": key[0], "value": value, "reason": reason})
            except TimeoutError:
                allowed = None
            self.guard()
        except Cancelled:
            self.emit("consent", status="cancelled", code="cancelled")
            raise
        if allowed is not True:
            code = "recipient_denied" if key[0] == "domain" else "approval_refused"
            self.denied[key] = "approval_timeout" if allowed is None else code
            self.emit("consent", status="timeout" if allowed is None else "refused", code=self.denied[key])
            reason = "审批超时，未执行新增请求。" if allowed is None else "新增范围未获授权。"
            raise Denied(reason + "请使用原范围。", self.denied[key])
        self._limits(None, 0)
        self.emit("consent", status="approved", code="approved")

    def _query(self, fields, language="original", extra_topic=None):
        if (not isinstance(fields, list) or len(fields) > 24 or
                any(not isinstance(k, str) or k not in self.terms for k in fields)
                or language not in ("original", "en")):
            raise Denied("搜索只能使用本轮授权字段编号。", "field_not_allowed")
        selected = set(fields)
        selected.add("service")
        words = [v for k, v in self.terms.items() if k in selected]
        if not words:
            raise Denied("请选择已授权的公开字段。", "field_not_allowed")
        if extra_topic is not None:
            if not isinstance(extra_topic, str) or extra_topic not in ALIASES:
                raise Denied("请选择本轮可申请的主题。", "field_not_allowed")
            self._check_extension(("query", self._topic(extra_topic)))
            if extra_topic not in self.extra_topics():
                raise Denied("已有的公开主题请用原字段编号搜索。", "field_not_allowed")
            words.append(extra_topic)
        query = " ".join(dict.fromkeys(ALIASES.get(v, v) if language == "en" else v for v in words))
        if len(query) > 180:
            raise Denied("查询不能超过180字，请减少公开字段。", "invalid_length")
        if query.casefold() in self.queries:
            raise Denied("该查询已执行，请复用原有候选或换一组字段。", "repeated_query")
        return query

    def _page(self, link):
        url = next((u for u, k in self.links.items() if k == link), None)
        if not url:
            raise Denied("请先搜索，再使用返回的 L 编号。", "unknown_link")
        if url in self.seen:
            raise Denied("该页面已请求过，请回看已有结果或证据目录。", "repeated_link")
        host = urlsplit(url).hostname
        if host not in self.domains:
            self._check_extension(("domain", host))
        return url

    def preflight(self, name, args):
        """No prompts, traffic, charges or state changes. The key is private to the turn."""
        if name == "read_webpage" and set(args) == {"link"}:
            url = self._page(args["link"])
            self._limits("read", self.http_cost(name))
            return "read:" + url
        if (name not in ("search_web", "request_search") or "fields" not in args
                or set(args) - {"fields", "language", "extra_topic"}
                or (name == "search_web" and "extra_topic" in args)
                or (name == "request_search" and args.get("extra_topic") is None)):
            raise Denied("请按本轮工具定义提供参数。", "field_not_allowed")
        query = self._query(**args)
        self._limits("search", self.http_cost(name))
        return "query:" + query.casefold()

    def _authorize_page(self, url):
        host = urlsplit(web_tools.public_url(url)).hostname
        if host not in self.domains:
            self._consent(("domain", host), url, "本轮读取该主机的公开页面，新增接收方 " + host)
            self.domains.add(host)

    def _exchange(self, event):
        """Called by the HTTP implementation, after reservation and DNS resolution."""
        if event == "receive":
            self.http_received += 1
        else:
            self.guard()
            self._limits(None, 0)
            if event == "check":
                return
            self.http_sent += 1
        self.emit(event, http_reserved=self.counts["http"],
                  http_sent=self.http_sent, http_received=self.http_received)
        if event == "receive":
            self.guard()

    def _before(self, url, *, search):
        self.guard()
        http = 0 if self.controlled else 1
        self._limits(None, http)
        if search:
            if url != web_tools.SEARCH_URL:
                raise Denied("搜索服务与授权不符。", "recipient_denied")
        else:
            self._authorize_page(url)
        self.guard()
        self._limits(None, http)
        self.counts["http"] += http
        return None if self.controlled else self._exchange

    def _links(self, urls, limit=None):
        result = []
        for url in urls:
            try:
                url = web_tools.public_url(url)
            except ValueError:
                continue
            if self.auto and mismatch_reason(url, "", self.filters):
                continue
            key = self.links.setdefault(url, "L" + str(len(self.links) + 1))
            result.append({"link": key, "url": url})
            if len(result) == limit:
                break
        return result

    def search(self, fields, language="original", extra_topic=None):
        self.guard()
        # Preserve direct callers that supplied an already approved topic by
        # name. The public search_web schema never accepts that parameter.
        if isinstance(fields, list) and extra_topic in self.terms.values():
            fields = [*fields, next(k for k, v in self.terms.items() if v == extra_topic)]
            extra_topic = None
        query = self._query(fields, language, extra_topic)
        http = self.http_cost("search_web")
        self._limits("search", http)
        if extra_topic is not None:
            self._consent(("query", self._topic(extra_topic)), query, "向搜索服务增加本次公开查询主题")
        self.guard()
        deadline = self._limits("search", http)
        self.counts["search"] += 1
        self.queries.add(query.casefold())
        if self.controlled:
            self.emit("transport", approved_query=query)
        try:
            urls = self.transport.search_public_web(
                approved_query=query, deadline=deadline,
                before_request=lambda url: self._before(url, search=True))
        except OSError as error:
            raise web_tools.WebToolError("公开搜索请求未完成。") from error
        self.guard()
        candidates = self._links(urls, limit=web_tools.MAX_CANDIDATES)
        if self.auto:
            # Consent covers only hosts returned by the approved search tool,
            # never a new host from a redirect or an anchor in an article.
            pasted = {seed["url"] for seed in self.seeds}
            for entry in candidates:
                host = urlsplit(entry["url"]).hostname
                if ("domain", host) not in self.denied:
                    self.domains.add(host)
                    if entry["url"] not in pasted:
                        self.search_urls.add(entry["url"])
        return {"candidates": candidates, "note": "搜索线索，需读取适用正文。"}

    def read(self, link):
        self.guard()
        url = self._page(link)
        http = self.http_cost("read_webpage")
        self._limits("read", http)
        self._authorize_page(url)
        self.guard()
        deadline = self._limits("read", http)
        self.counts["read"] += 1
        self.seen.add(url)
        if self.controlled:
            self.emit("transport", target=url)
        hops = []

        def page_request(hop):
            hops.append(hop)
            return self._before(hop, search=False)

        try:
            try:
                page = self.transport.read_public_page(url, deadline=deadline, before_request=page_request)
            except web_tools.WebToolError as error:
                # No extra recipient for pasted URLs, anchors, manual scopes,
                # private addresses or redirects. The copy consumes three HTTP
                # slots (MCP setup + call) under this same logical page read.
                copy = getattr(self.transport, "read_search_copy", None)
                if (not self.auto or self.copy_attempted or url not in self.search_urls
                        or hops != [url] or not callable(copy)
                        or error.code not in {"connect_failed", "http_412", "empty_document"}
                        or self.counts["http"] + 3 > 12):
                    raise
                self.guard()
                self._limits(None, 3)
                self.copy_attempted = True
                page = copy(url, deadline=deadline, before_request=lambda hop: self._before(hop, search=True))
                if page.get("url") != url or page.get("retrieval") != "exa":
                    raise web_tools.WebToolError("公开网页来源无法核对。", "copy_unavailable")
        except OSError as error:
            raise web_tools.WebToolError("网页请求未完成。") from error
        self.guard()
        self.seen.add(page["url"])
        page["original_url"] = url
        rows = page.get("links", [])
        if self.auto:
            reason = mismatch_reason(page["url"], page.get("title", ""), self.filters, page.get("text", ""))
            if reason:
                raise Denied("此页面的地区或支付渠道不符。", reason)
            # Surface terms buried in footers before filling the link limit with navigation.
            rows = sorted(rows, key=lambda row: not web_tools.TERMS_LINK.search(row["url"] + " " + row.get("label", "")))
        # Number only the links returned in the observation, never a hidden tail.
        page["links"] = self._links((row["url"] for row in rows), limit=25)
        if self.auto:
            titles = {row["url"]: row.get("label", "")[:80] for row in rows}
            for entry in page["links"]:
                if title := titles.get(entry["url"]):
                    entry["label"] = title
        return page
