"""Canonicalize public URLs and convert fetched excerpts into bounded evidence."""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from materials import Material


URL_PATTERN = re.compile(r"""(?:https?://|www\.)[^\s<>"'，。；！？、）】」》]+""", re.IGNORECASE)
PUBLIC_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")
EXCERPT = re.compile(r"「([^」\n]{2,500})」")
PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".test", ".invalid", ".onion")
PUBLIC_QUERY_KEYS = {"plan", "product", "sku", "tier", "locale", "region", "lang"}
MAX_WEB_PAGES = 8
MAX_WEB_CHARS = 60_000


def public_query(query):
    try:
        pairs = parse_qsl(query, max_num_fields=40)
    except ValueError:
        return ""
    return urlencode([
        (key, value) for key, value in pairs
        if key.lower() in PUBLIC_QUERY_KEYS and re.fullmatch(r"[\w.-]{1,48}", value)
    ])


def public_links(message):
    links = []
    saw_link = False
    for match in URL_PATTERN.finditer(message):
        saw_link = True
        url = match.group().rstrip(".,;:!?)\]}）")
        if len(url) > 2048 or "\\" in url:
            continue
        if url.lower().startswith("www."):
            url = "https://" + url
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
            port = parsed.port
        except (UnicodeError, ValueError):
            continue
        if (parsed.username is not None or port not in (None, 80, 443)
                or not PUBLIC_DOMAIN.fullmatch(host) or host.endswith(PRIVATE_SUFFIXES)):
            continue
        link = urlunsplit((parsed.scheme.lower(), host, parsed.path or "/", public_query(parsed.query), ""))
        if link not in links:
            links.append(link)
        if len(links) == 3:
            break
    return links, saw_link


def web_materials(search, turn):
    if search.get("status") != "complete":
        return []
    # Built-in tools provide actual page text, never model-written search snippets.
    if "pages" in search:
        pages = search["pages"]
        if not isinstance(pages, list):
            return []
        materials = []
        remaining = MAX_WEB_CHARS
        for page in pages[:MAX_WEB_PAGES]:
            if not isinstance(page, dict) or not all(isinstance(page.get(key), str) for key in ("url", "title", "text")):
                continue
            links, _ = public_links(page["url"])
            if not links or links[0] != page["url"] or not page["text"].strip():
                continue
            text = page["text"][:min(10000, remaining)]
            if not text.strip():
                break
            materials.append(Material(f"W{len(materials) + 1}", page["title"][:160] or page["url"], "web",
                                      text, url=page["url"], turn=turn))
            remaining -= len(text)
        return materials
    excerpts = {}
    for part in search["results"]:
        text = part["text"]
        lines = {}
        for citation in part["citations"]:
            start, end = citation["start"], citation["end"]
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
                continue
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", end)
            if line_end == -1:
                line_end = len(text)
            lines.setdefault((line_start, line_end), {})[citation["url"]] = citation["title"]
        for (start, end), sources in lines.items():
            matches = EXCERPT.findall(text[start:end])
            if len(sources) != 1 or len(matches) != 1:
                continue
            url, title = next(iter(sources.items()))
            excerpts.setdefault((url, matches[0]), title)
    return [
        Material(f"W{index}", title, "web", excerpt, url=url, turn=turn)
        for index, ((url, excerpt), title) in enumerate(list(excerpts.items())[:10], start=1)
    ]
