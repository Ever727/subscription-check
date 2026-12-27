"""Per-request view over a frozen, authorized set of sources.

No database handle, filesystem paths or ambient session are available here.
Prose statements and quoted prices are deliberately opaque to this module.
"""
from datetime import datetime, timezone
import re
from unicodedata import normalize


CHUNK = 1800
# Reserve room for search + a read with neighbours before drafting and review.
# The same arrangement drives preview and execution. Current request is separate.
DIRECT_TEXT = 6 * CHUNK
DIRECT_IMAGES = 3
# Shared allowlist for the model's catalog, text fragments and image reads.
# Local capture timestamps track storage events and stay in the session.
FIELDS = ("id", "kind", "turn", "version", "label", "mode", "same_subscription",
          "later_observation", "page", "basis", "corrects", "url", "corrected",
          "region", "offset", "retrieved_at", "observed_at", "truncated", "retrieval")
MARK = re.compile(r"〔([^〔〕\n]*)〕")


def _metadata(doc):
    return {k: doc[k] for k in FIELDS if k in doc}


def _normalize(text):
    return normalize("NFKC", text).casefold()


def _matching_parts(doc, query):
    # Use the same literal full-text lookup for initial and follow-up reads.
    # Include the next few characters so phrases can cross a chunk boundary.
    text = doc["content"]
    for i in range(0, len(text), CHUNK):
        if query in _normalize(text[i:i + CHUNK + len(query) - 1]):
            yield i // CHUNK + 1


def _window(n, total):
    return set(range(max(1, n - 1), min(n + 1, total) + 1))


def _unread(total, seen):
    """Compact inclusive ranges, also for pages with hundreds of parts."""
    ranges = []
    start = 1
    for end in [*sorted(seen), total + 1]:
        if end > start:
            ranges.append([start, end - 1])
        start = end + 1
    return ranges


class Catalog:
    def __init__(self, draft):
        self.number = draft["number"]
        self.request = draft["message"]
        self.docs = {d["id"]: d for d in draft["documents"]}
        self.facts = draft["memory"].get("facts", [])
        if len(self.docs) != len(draft["documents"]):
            raise ValueError("材料编号重复，请重新预览。")
        self.seen = {}
        self.web = []
        # Prioritize original context and both sides of a dispute using only
        # explicit pointers, without guessing a user goal or choosing a price.
        edits = {}
        for d in self.docs.values():
            if d["kind"] == "correction" and "offset" in d:
                edits.setdefault(d["corrects"], []).append(d["offset"] // CHUNK + 1)
        priority = {key for f in self.facts if f.get("status") == "disputed"
                    or f.get("kind") in ("choice", "assumption") for key in f["sources"]}
        first = min((x["turn"] for x in self.docs.values() if x["kind"] == "user"), default=None)
        ordered = sorted(self.docs.values(), key=lambda x: (
            x["turn"] != self.number, x["kind"] != "correction", x["id"] not in edits,
            x["turn"] != first, x["id"] not in priority, -x["turn"]))
        text, images = DIRECT_TEXT, DIRECT_IMAGES
        for doc in ordered:
            key = doc["id"]
            if doc["kind"] == "image":
                if images > 0:
                    self.seen[key] = {1}
                    images -= 1
            elif doc["kind"] == "user" and doc["turn"] == self.number:
                # The current user request is always present in full.
                self.seen[key] = set(range(1, self.parts(doc) + 1))
            elif text >= min(CHUNK, len(doc["content"])):
                n = min(self.parts(doc), max(1, text // CHUNK), 3)
                # For a long, masked document include the corrected passage
                # even when it is far beyond the initial pages.
                selected = [*edits.get(key, []), *range(1, n + 1)]
                self.seen[key] = set(list(dict.fromkeys(selected))[:n])
                text -= min(n * CHUNK, len(doc["content"]))

        # After reserving space for other sources, a selected public page may
        # still fit in full. Keep its final clauses available on follow-ups.
        for doc in ordered:
            key = doc["id"]
            if doc["kind"] != "web" or key not in self.seen:
                continue
            extra = len(doc["content"]) - len(self.seen[key]) * CHUNK
            if 0 < extra <= text:
                self.seen[key] = set(range(1, self.parts(doc) + 1))
                text -= extra

    @staticmethod
    def parts(doc):
        if doc["kind"] == "image":
            return 1
        return max(1, (len(doc["content"]) + CHUNK - 1) // CHUNK)

    def access(self):
        return {"direct": list(self.seen),
                "on_demand": [k for k in self.docs if k not in self.seen],
                "partial": [k for k in self.seen if self.parts(self.docs[k]) > len(self.seen[k])]}

    def incomplete(self):
        """Only authorized IDs. Never treat a search hit as a completed read."""
        access = self.access()
        return {k: v for k, v in {
            "unread": access["on_demand"], "partial": access["partial"],
            "truncated": [k for k, doc in self.docs.items() if doc.get("truncated")],
        }.items() if v}

    def _visible(self, doc):
        entry = _metadata(doc)
        key = doc["id"]
        chunks = self.seen.get(key, set())
        total = self.parts(doc)
        if not chunks:
            entry["read_required"] = True
            entry["parts"] = total
        elif doc["kind"] == "image":
            entry["image_attached"] = True
        elif len(chunks) == total:
            entry["text"] = doc["content"]
        else:
            entry.update(parts=total, partial=True, fragments=[
                {"id": f"{key}.{n}", "text": doc["content"][(n-1)*CHUNK:n*CHUNK]}
                for n in sorted(chunks)])
            if doc["kind"] == "web":
                entry["unread_ranges"] = _unread(total, chunks)
        return entry

    def view(self):
        entries = []
        for doc in self.docs.values():
            entry = self._visible(doc)
            # The complete current request is already in the role packet.
            # Keep its citable ID without sending long pasted terms twice.
            if (doc["kind"] == "user" and doc["turn"] == self.number
                    and len(self.request) > CHUNK and entry.get("text") == self.request):
                del entry["text"]
                entry["text_ref"] = "request"
            entries.append(entry)
        return entries

    def images(self, keys=None):
        parts = []
        for key in self.seen if keys is None else keys:
            doc = self.docs[key]
            if doc["kind"] == "image" and key in self.seen:
                parts.extend([{"type": "text", "text": f"〔{key}〕处理后页面"},
                              {"type": "image_url", "image_url": {"url": doc["content"]}}])
        return parts

    def read(self, source, *, image=False):
        key, dot, part = source.partition(".")
        doc = self.docs.get(key)
        if not doc or (doc["kind"] == "image") != image:
            raise ValueError("source_unavailable")
        if dot and (image or not re.fullmatch(r"[1-9]\d{0,5}", part)):
            raise ValueError("invalid_fragment")
        n = int(part) if part else 1
        if n > self.parts(doc):
            raise ValueError("invalid_fragment")
        if image:
            self.seen[key] = {1}
            return self._visible(doc)
        # Include neighbors so that a rate cannot be read apart from the
        # immediately preceding/following condition at a chunk boundary.
        parts = _window(n, self.parts(doc))
        self.seen.setdefault(key, set()).update(parts)
        if self.parts(doc) == 1:
            return self._visible(doc)
        coverage = ({"unread_ranges": _unread(self.parts(doc), self.seen[key])}
                    if doc["kind"] == "web" else {})
        return {**_metadata(doc), **coverage, "parts": self.parts(doc),
                "fragments": [{"id": f"{key}.{i}", "text": doc["content"][(i-1)*CHUNK:i*CHUNK]}
                              for i in sorted(parts)]}

    def search(self, query, turn=None, kind=None, offset=0):
        # Return locators only. No excerpt becomes citable until read.
        query = _normalize(query)
        hits = []
        for key, doc in self.docs.items():
            if (turn and turn != doc["turn"]) or (kind and kind != doc["kind"]):
                continue
            if doc["kind"] == "image":
                if query in _normalize(doc["label"]):
                    hits.append({"source": key, "turn": doc["turn"], "kind": "image"})
                continue
            for n in _matching_parts(doc, query):
                source = key if self.parts(doc) == 1 else f"{key}.{n}"
                hits.append({"source": source, "turn": doc["turn"], "kind": doc["kind"]})
        for fact in self.facts:
            if query not in _normalize(fact["statement"]):
                continue
            for key in fact["sources"]:
                doc = self.docs.get(key)
                if not doc or (turn and turn != doc["turn"]) or (kind and kind != doc["kind"]):
                    continue
                hits.append({"source": key, "turn": doc["turn"], "kind": doc["kind"],
                             "via_fact": fact["id"], "status": fact["status"]})
        return {"matches": hits[offset:offset+12], "more": len(hits) > offset+12,
                "note": "请按 source 回读原文后引用。"}

    def register(self, page, find=()):
        if not page.get("text"):
            raise ValueError("empty_page")
        doc = {"id": f"W{self.number}_{len(self.web)+1}", "kind": "web",
               "turn": self.number, "label": page.get("title") or "公开页面",
               "url": page["url"], "original_url": page["original_url"],
               "truncated": bool(page.get("truncated")), "content": page["text"],
               "retrieved_at": datetime.now(timezone.utc).isoformat()}
        if page.get("retrieval") == "exa":
            doc["retrieval"] = "exa"
        self.web.append(doc)
        self.docs[doc["id"]] = doc
        total = self.parts(doc)
        locations = set()
        if len(doc["content"]) <= DIRECT_TEXT:
            selected = set(range(1, total + 1))
        else:
            # Keep the entire page in the authorized catalog. On first read, use
            # model-chosen terms only, bounded by the same direct-text allowance.
            selected = set()
            for term in find:
                matches = list(_matching_parts(doc, _normalize(term.strip())))
                locations.update(matches)
                hit = next((n for n in matches if n not in selected), None)
                if hit:
                    nearby = _window(hit, total)
                    if len(selected | nearby) * CHUNK <= DIRECT_TEXT:
                        selected.update(nearby)
            if not selected:
                selected = _window(1, total)
        self.seen[doc["id"]] = selected
        result = {**self._visible(doc), "links": page.get("links", [])}
        if unseen := sorted(locations - selected):
            result["unread_matches"] = [f"{doc['id']}.{n}" for n in unseen[:12]]
        return result

    def citations(self, answer):
        refs, bad = [], []
        # A valid inner label must not hide a malformed outer reference.
        remainder = MARK.sub("", answer)
        if "〔" in remainder or "〕" in remainder:
            bad.append("引用括号不完整、嵌套或跨行")
        for label in dict.fromkeys(MARK.findall(answer)):
            key, dot, part = label.partition(".")
            doc = self.docs.get(key)
            if key not in self.seen or (
                    not dot and doc["kind"] == "web" and len(self.seen[key]) < self.parts(doc)
            ) or dot and (
                    doc["kind"] == "image" or not re.fullmatch(r"[1-9]\d{0,5}", part)
                    or int(part) not in self.seen[key]):
                bad.append(label[:48])
                continue
            row = {"label": label, "source_id": key, "turn": doc["turn"],
                   "source_version": doc.get("version", 1), "kind": doc["kind"]}
            if dot:
                start = (int(part)-1)*CHUNK
                row.update(start=start, end=min(start+CHUNK, len(doc["content"])))
            refs.append(row)
        return refs, bad


def preview_access(draft):
    return Catalog(draft).access()
