"""Bounded multi-query research. Network access is supplied by web_tools."""

from datetime import datetime, timezone
import hashlib
import re
import time
from urllib.parse import unquote, urljoin, urlsplit

from web_evidence import MAX_WEB_CHARS, MAX_WEB_PAGES, public_links
from web_scope import FOLLOW_UP_TOPICS


MAX_SEARCHES = 4
MAX_FETCHES = 16
MAX_DEPTH = 2
MAX_FRONTIER = 60
TOPICS = {
    "price": ("价格与优惠", r"价格|优惠|首月|首期|[0-9]+\s*元|pric(?:e|es|ing)|cost|trial", "订阅价格 套餐 subscription pricing plans"),
    "renewal": ("续费与扣费", r"续费|扣费|计费|renew|billing|recurring", "自动续费 扣费周期 auto renewal billing"),
    "cancel": ("取消与截止时间", r"取消|退订|截止|cancel|terminat", "取消订阅 截止时间 cancel subscription deadline"),
    "refund": ("退款与权益", r"退款|退费|权益|refund|reimburse|entitlement", "退款 取消后权益 refund subscription benefits"),
    "terms": ("协议与承诺期", r"协议|条款|承诺|最低期限|违约|terms|agreement|commitment|minimum term", "会员服务协议 最低期限 subscription terms minimum commitment"),
}
PATTERNS = {key: re.compile(value[1], re.I) for key, value in TOPICS.items()}
RELATED = re.compile(r"订阅|会员|付费|价格|续费|扣费|退款|取消|退订|条款|协议|帮助|支持|subscription|membership|pricing|billing|renew|refund|cancel|terms|agreement|help|support|legal", re.I)
SUBSCRIPTION = re.compile(r"订阅|会员|续费|扣费|退款|退订|subscription|membership|billing|renew|refund|itunes|media.services|媒体服务", re.I)
IRRELEVANT = re.compile(r"privacy|cookies?|careers?|investor|certification|training|repair|隐私|招聘|投资者|维修|培训|认证计划", re.I)
ACCOUNT_ACTION = re.compile(r"/(?:sign-?in|sign-?out|log-?in|log-?out|checkout)(?:/|$)|/account/manage/", re.I)


def canonical(url):
    links, _ = public_links(url)
    return links[0] if len(links) == 1 else ""


def domain_of(url):
    host = urlsplit(url).hostname or ""
    # Only remove www, never guess a registrable domain (co.uk, com.cn, etc.).
    return host[4:] if host.startswith("www.") else host


def within_domain(url, domain):
    host = urlsplit(url).hostname or ""
    return host == domain or host.endswith("." + domain)


def related_links(url, anchors):
    """Footer/navigation links are discovery hints, never subscription evidence."""
    links = {}
    for anchor in anchors:
        href, label = anchor[:2]
        if not href or href.startswith("#"):
            continue
        candidate = canonical(urljoin(url, href))
        if not candidate or candidate == url or ACCOUNT_ACTION.search(urlsplit(candidate).path):
            continue
        hint = label + " " + unquote(urlsplit(candidate).path)
        if not RELATED.search(hint) or IRRELEVANT.search(hint):
            continue
        score = sum(bool(pattern.search(hint)) for pattern in PATTERNS.values()) * 5
        score += 20 if SUBSCRIPTION.search(hint) else 0
        score += 3 if within_domain(candidate, domain_of(url)) else 0
        # Navigation remains discoverable, but it must not displace relevant
        # search hits and links in the article (e.g. an entire device manual).
        score -= 20 if len(anchor) > 2 and anchor[2] == "navigation" else 0
        links[candidate] = max(score, links.get(candidate, -1))
    return [{"url": link, "score": score} for link, score in
            sorted(links.items(), key=lambda item: -item[1])[:MAX_FRONTIER]]


def select_passages(text, limit):
    """Keep verbatim windows for each topic, including clauses late in long pages."""
    if len(text) <= limit:
        return text
    windows = [(0, 1500), (max(0, len(text) - 1000), len(text))]
    # A topic gets its own window budget so repeated pricing mentions cannot
    # crowd out a cancellation/refund clause far down a long agreement.
    for pattern in PATTERNS.values():
        selected_end = -1
        count = 0
        for match in pattern.finditer(text):
            if match.start() <= selected_end:
                continue
            end = min(len(text), match.end() + 500)
            windows.append((max(0, match.start() - 200), end))
            selected_end = end
            count += 1
            if count == 2:
                break
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return "\n[…]\n".join(text[start:end] for start, end in merged)[:limit]


def search_query(service, channel, focus, *, domain="", keywords=""):
    return " ".join(part for part in
                    (service, channel, "site:" + domain if domain else "", "官方 official", keywords or "subscription terms", focus)
                    if part)


def topic_order(focus):
    if "退款条件" in focus:
        return ["refund", "cancel", "terms", "renewal", "price"]
    if "取消" in focus:
        return ["cancel", "refund", "terms", "renewal", "price"]
    if "自动续费" in focus:
        return ["renewal", "price", "terms", "cancel", "refund"]
    return list(TOPICS)


def run_research(service, channel, *, links, focus, deadline, search, read, progress=None, assess=None):
    """Interleave searches and linked-page reads, retaining partial successes."""
    research = {"queries": [], "reads": [], "followed_links": 0, "stop_reason": "finished",
                "uncovered_topics": [], "limits": {"searches": MAX_SEARCHES, "pages": MAX_WEB_PAGES,
                                                     "requests": MAX_FETCHES, "link_depth": MAX_DEPTH}}
    result = {"status": "no_sources", "queried_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "results": [], "pages": [], "research": research}
    seeds = list(dict.fromkeys(filter(None, (canonical(url) for url in links))))[:3]
    domains = list(dict.fromkeys(domain_of(url) for url in seeds))
    frontier, queued, seen, fingerprints = [], set(), set(), set()
    mentioned, searched_topics = set(), set()
    reads_since_search, total_chars = 0, 0
    assessed_pages = 0
    directed = False
    order = topic_order(focus)
    focused = order[:2] if any(word in focus for word in ("退款", "取消", "自动续费", "费用", "计费")) else []

    def enqueue(url, depth, via, parent="", score=0):
        url = canonical(url)
        if not url or url in queued or url in seen or depth > MAX_DEPTH:
            return
        if via != "provided" and channel == "官网" and urlsplit(url).hostname == "apps.apple.com":
            return
        queued.add(url)
        frontier.append({"url": url, "depth": depth, "via": via, "parent": parent, "score": score})
        frontier.sort(key=lambda item: -item["score"])
        if len(frontier) > MAX_FRONTIER:
            dropped = frontier.pop()
            queued.discard(dropped["url"])

    for url in seeds:
        enqueue(url, 0, "provided", score=100)

    while True:
        if progress:
            progress("searching", f"已搜索 {len(research['queries'])} 次，取得 {len(result['pages'])} 页正文…")
        if time.monotonic() >= deadline:
            research["stop_reason"] = "time_limit"
            break
        if len(result["pages"]) >= MAX_WEB_PAGES:
            research["stop_reason"] = "page_limit"
            break
        if total_chars >= MAX_WEB_CHARS:
            research["stop_reason"] = "text_limit"
            break
        if len(research["reads"]) >= MAX_FETCHES:
            research["stop_reason"] = "request_limit"
            break
        count = len(research["queries"])
        # The public extraction can select one missing topic. It only sees
        # evidence already collected, and cannot replace our query builder.
        # No useful material yet? Continue the normal bounded discovery loop.
        pages = result["pages"]
        decision = None
        if (assess and not directed and count < MAX_SEARCHES and len(pages) > assessed_pages
                and (len(pages) >= 3 or not frontier or count >= MAX_SEARCHES - 1)
                and not any(item["via"] == "provided" for item in frontier)):
            assessed_pages = len(pages)
            decision = assess(pages)
            if decision is not None:
                topic, source_url = decision
                if topic not in FOLLOW_UP_TOPICS:
                    break
                if time.monotonic() >= deadline:
                    research["stop_reason"] = "time_limit"
                    break
                if source_url:
                    if source_url not in {page["url"] for page in pages}:
                        break
                    domain = domain_of(source_url)
                else:
                    domain = "" if service else domains[0]
                label, keywords = FOLLOW_UP_TOPICS[topic]
                directed = True
        if directed and decision is None and (reads_since_search >= 4 or len(pages) >= assessed_pages + 3):
            break
        discovery = (not directed and count < MAX_SEARCHES and (service or domains)
                     and (not frontier or reads_since_search >= 2))
        if discovery:
            # Start with service discovery if no URL was supplied, then use
            # observed domains. The final query can explore other official hosts.
            broad = bool(service) and (not seeds and count == 0 or count == MAX_SEARCHES - 1)
            domain = "" if broad or not domains else domains[0]
            missing = [key for key in order if key not in mentioned]
            # A passing keyword mention is not an answer. Always investigate
            # the question's main topics before spending queries on other gaps.
            options = [key for key in [key for key in focused if key in missing] + focused + missing + order
                       if key not in searched_topics]
            topic = options[0] if options else order[count % len(order)]
            searched_topics.add(topic)
            keywords = TOPICS[topic][2]
            label = TOPICS[topic][0]
        if discovery or decision is not None:
            query = {"query": search_query(service, channel, focus, domain=domain, keywords=keywords),
                     "domain": domain, "topic": label, "status": "complete", "found": 0}
            if directed:
                query["by"] = "model"
            research["queries"].append(query)
            if progress:
                progress("searching", "正在查找" + query["topic"] + "…")
            reads_since_search = 0
            try:
                candidates = search(service, channel, focus, deadline, domain=domain, keywords=keywords)
                # A site: query is only a hint to the provider. Enforce its
                # domain boundary locally without labelling any host official.
                candidates = [url for url in candidates if not domain or within_domain(url, domain)]
                query["found"] = len(candidates)
                for url in candidates:
                    if directed and url in queued:
                        for candidate in frontier:
                            if candidate["url"] == url:
                                candidate["score"] = 90
                    else:
                        enqueue(url, 0, "search", score=90 if directed else 20)
            except ValueError as error:
                query.update(status="error", message=str(error))
            continue
        if not frontier:
            break
        # Prefer the starting service's host to generic global-site links or
        # unrelated hosts returned earlier by a broad query. Other hosts remain
        # eligible, especially when linked by a relevant subscription page.
        frontier.sort(key=lambda item: -(item["score"] + (15 if domains and within_domain(item["url"], domains[0]) else 0)))
        item = frontier.pop(0)
        url = item["url"]
        queued.discard(url)
        if url in seen:
            continue
        seen.add(url)
        reads_since_search += 1
        record = {"url": url, "via": item["via"], "parent": item["parent"],
                  "depth": item["depth"], "status": "read"}
        if progress:
            progress("reading", "正在读取 " + domain_of(url) + " 的相关页面…")
        research["reads"].append(record)
        if item["via"] == "link":
            research["followed_links"] += 1
        try:
            page = read(url, deadline=deadline)
            final = page["url"]
            record["url"] = final
            if final != url and final in seen:
                record["status"] = "duplicate"
                continue
            seen.add(final)
            if domain_of(final) not in domains:
                domains.append(domain_of(final))
            if item["depth"] < MAX_DEPTH:
                for linked in page.get("links", []):
                    enqueue(linked["url"], item["depth"] + 1, "link", final, 10 + linked["score"])
            if not page["text"]:
                record["status"] = "navigation"
                continue
            fingerprint = hashlib.sha256(page["text"].encode()).hexdigest()
            if fingerprint in fingerprints:
                record["status"] = "duplicate"
                continue
            fingerprints.add(fingerprint)
            text = page["text"][:MAX_WEB_CHARS - total_chars]
            total_chars += len(text)
            evidence = {key: page[key] for key in ("url", "title")}
            evidence.update(text=text, truncated=page.get("truncated", False) or len(text) < len(page["text"]),
                            discovered_by=item["via"], referring_url=item["parent"])
            result["pages"].append(evidence)
            mentioned.update(key for key, pattern in PATTERNS.items() if pattern.search(text))
        except ValueError as error:
            record.update(status="error", message=str(error))

    research["uncovered_topics"] = [TOPICS[key][0] for key in order if key not in mentioned]
    research["read_count"] = sum(item["status"] in ("read", "navigation", "duplicate") for item in research["reads"])
    research["source_count"] = len(result["pages"])
    errors = [item["message"] for item in research["queries"] + research["reads"] if item["status"] == "error"]
    if result["pages"]:
        result["status"] = "complete"
        notes = ["已结合入口、相关链接和关键词查找；这些资料不代表已穷尽全部条款。"]
        if errors:
            notes.append("部分搜索或网页无法读取，保留了已读到的正文。")
        if research["stop_reason"] != "finished":
            notes.append("已达到本轮查找上限，可能还有未读取的页面。")
        if any(page["truncated"] for page in result["pages"]):
            notes.append("较长页面只保留相关原文段落，可打开来源查看全文。")
        result["note"] = "".join(notes)
    else:
        result["status"] = "error" if errors and not research["reads"] else "no_sources"
        result["message"] = errors[0] if errors else "没有找到可读取的公开正文。可以补充官网链接、页面文字或截图。"
    return result
