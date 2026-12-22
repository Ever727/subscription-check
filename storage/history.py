"""Translate public sessions to SQLite records without duplicating image data."""

import base64
import json

from agent.state import CONTRACT, SNAPSHOTS

HISTORY_FIELDS = ("label", "kind", "url", "content", "retrieved_at", "truncated")


def raw_content(material):
    if material["kind"] == "image":
        return base64.b64decode(material["content"].split(",", 1)[1], validate=True)
    return material["content"].encode("utf-8")


def material_size(turn):
    total = len(turn["message"].encode("utf-8"))
    if turn.get("correction"):
        total += sum(len(turn["correction"][key].encode("utf-8")) for key in ("old", "new", "basis"))
    for item in turn["materials"]:
        if item["kind"] == "image":
            data = item["content"]
            encoded_size = len(data) - data.index(",") - 1
            total += encoded_size // 4 * 3 - data[-2:].count("=")
        else:
            total += len(item["content"].encode("utf-8"))
    for item in turn.get("result", {}).get("state", {}).get("sources", []):
        total += len(item["content"].encode("utf-8"))
    return total


def snapshot(session):
    turns = []
    for turn in session["turns"]:
        files, metadata = [], []
        for item in turn["materials"]:
            name = item["label"]
            if item["kind"] == "text":
                name = name.rsplit(".", 1)[0] + ".txt"
            files.append((name, raw_content(item)))
            metadata.append({k: v for k, v in item.items() if k != "content"})
        payload = {k: v for k, v in turn.items() if k not in ("number", "message", "materials")}
        turns.append({"number": turn["number"], "message": turn["message"], "model_label": turn["model"],
                      "answer": {**payload, "materials": metadata}, "files": files})
    version = SNAPSHOTS.get(session.get("contract_version"), "agent-v2")
    return {"revision": session["revision"], "context": {"version": version}, "turns": turns}


def restore(identifier, saved, *, v25=False):
    version = saved["context"].get("version")
    contract = next((c for c, fmt in SNAPSHOTS.items() if fmt == version), None)
    expected = CONTRACT if v25 is True else v25
    legacy = version != SNAPSHOTS.get(expected, "agent-v2")
    turns = []
    for record in saved["turns"]:
        base = {"number": record["number"], "message": record["message"], "model": record["model_label"]}
        if version not in ("agent-v2", *SNAPSHOTS.values()):
            # Do not infer account facts or turn old files into model inputs.
            answer = record["answer"]
            reply = answer.get("reply") if isinstance(answer, dict) else None
            paragraphs = (reply.get("paragraphs") or []) if isinstance(reply, dict) else []
            text = "\n".join(p["text"] for p in paragraphs if isinstance(p, dict) and isinstance(p.get("text"), str))
            if not text:
                text = (json.dumps(answer, ensure_ascii=False, indent=2) if version is None
                        else "旧记录缺少可安全展示的正文。")
            turns.append({**base, "mode": "normal", "demo": False, "scope": {}, "materials": [],
                          "result": {"status": "legacy", "answer": text, "claims": [], "gaps": []}})
            continue
        payload = record["answer"]
        items = []
        if len(payload["materials"]) != len(record["files"]):
            raise ValueError("已保存会话的附件不完整。")
        for meta, (_, raw) in zip(payload["materials"], record["files"]):
            if meta["kind"] == "image":
                content = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
            else:
                content = raw.decode("utf-8")
            items.append({**meta, "content": content})
        turns.append({**base, **payload, "materials": items})
    return {"id": identifier, "revision": saved["revision"], "saved": True,
            **({"contract_version": contract} if contract else {}),
            "legacy": legacy, "turns": turns}


def history_for(turns, scope, mode, demo, include):
    """Select one task. Missing fields never implicitly grant search terms."""
    if mode == "switch" or (turns and turns[-1]["demo"] != demo):
        return "switch", []
    history = []
    for turn in reversed(turns):
        for key in ("service", "channel", "region", "plan"):
            old = turn["scope"].get(key)
            if old and scope[key] and old.casefold() != scope[key].casefold():
                return "switch", []
        if include:
            sources = turn["result"].get("state", {}).get("sources", [])
            history.append({"message": turn["message"], "mode": turn["mode"], "materials": turn["materials"],
                            "sources": [{k: item[k] for k in HISTORY_FIELDS if k in item}
                                        for item in sources if item.get("kind") == "web"]})
        if turn["mode"] == "switch":
            break
    return mode, history[::-1]
