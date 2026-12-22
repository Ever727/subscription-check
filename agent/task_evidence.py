"""Current-turn E/R aliases backed by versioned, stable local source locations."""
from .evidence import EvidenceError, Ledger, string
from .state import correction_source


def location(cite):
    return {k: cite[k] for k in ("source_id", "version", "turn_id", "offset", "region", "quote") if k in cite}


class TaskLedger(Ledger):
    def __init__(self, task, message, materials, history, mode):
        # The selected view already resolves corrections. Do not run the old
        # image-age heuristic or parse display prose as a correction command.
        super().__init__("", (), (), "normal")
        self.turn, self.mode = task["number"], mode
        self.refs = {}
        self.by_source = {}
        current = {**task, "message": message, "materials": materials, "mode": mode,
                   "sources": [correction_source(task["correction"])] if task.get("correction") else []}
        for row in (current, *history):
            number = row["number"]
            if row["message"].strip():
                self._register({"source_id": row["user_source_id"], "version": 1, "content": row["message"],
                                "kind": "user", "label": "用户原话", "mode": row["mode"]}, number)
            for item in (*row["materials"], *row.get("sources", ())):
                self._register(item, number)

    def _register(self, item, number):
        alias = self.add(item["label"], item["kind"], item["content"], number)
        key = (item["source_id"], item["version"])
        if key in self.by_source:
            raise EvidenceError("duplicate_source", "原件编号重复。")
        self.by_source[key] = alias
        self.records[alias].update(item, turn_id=number, read_ranges=[])

    def excerpt(self, key, offset=None, length=3200):
        item = super().excerpt(key, offset, length)
        if "text" in item:
            start = item["offset"]
            span = [start, start + len(item["text"])]
            ranges = self.records[key]["read_ranges"]
            if span[1] > start and span not in ranges:
                ranges.append(span)
            item["read_ranges"] = list(ranges)
        return item

    def resolve(self, anchor):
        alias = self.by_source.get((anchor["source_id"], anchor["version"]))
        if alias is None:
            raise EvidenceError("stale_reference", "原件未获准使用。")
        return self.citation({"id": alias, **anchor})

    def citation(self, ref):
        if isinstance(ref, str):
            if ref not in self.refs:
                raise EvidenceError("stale_reference", "没有该片段。")
            return self.refs[ref]
        if not isinstance(ref, dict):
            raise EvidenceError("invalid_quote", "请提供连续原文。")
        row = self._source(ref.get("id"))
        if any(k in ref and ref[k] != row[k] for k in ("source_id", "version", "turn_id")):
            raise EvidenceError("stale_reference", "原件或版本不匹配。")
        quote = string(ref, "quote", 600)
        if row["kind"] == "image":
            cite = super().citation(ref)
        else:
            if "region" in ref:
                raise EvidenceError("wrong_material", "文本请用字符位置。")
            text = row["content"]
            start = ref.get("offset", text.find(quote))
            if type(start) is not int or start < 0 or not text.startswith(quote, start) or "█" in quote:
                raise EvidenceError("invalid_quote", "原件中没有该连续引文。")
            if "offset" not in ref and text.find(quote, start+1) >= 0:
                choices, pos = [], start
                while pos >= 0 and len(choices) < 5:
                    choices.append({"offset": pos, "context": text[max(pos-32, 0):pos+len(quote)+32]})
                    pos = text.find(quote, pos+1)
                exc = EvidenceError("ambiguous_reference", "请选择对应位置，或引用包含标题的较长原文。")
                exc.errors = choices
                raise exc
            cite = {**row, "offset": start, "quote": quote, "context_offset": max(start-240, 0),
                    "context": text[max(start-240, 0):start+len(quote)+240]}
            del cite["content"]
        cite.pop("read_ranges", None)
        return cite

    def bind(self, ref):
        cite = self.citation(ref)
        for key, existing in self.refs.items():
            if location(cite) == location(existing):
                return key
        key = f"R{len(self.refs)+1}"
        self.refs[key] = cite
        return key
