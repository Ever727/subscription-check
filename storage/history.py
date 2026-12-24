"""Read and delete pre-V3 records in place. Never turn old answers into task memory."""
from base64 import b64encode
import json

from conversations import CONVERSATION_CHANGED, HistoryError


SNAPSHOTS = {"agent-v2", "agent-v2.5", "agent-v2.5-r2", "agent-v2.5-r3"}
WEB_FIELDS = ("label", "kind", "url", "content", "retrieved_at", "truncated")
NO_TEXT = "旧记录缺少可安全展示的正文。"


def exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversations'").fetchone() is not None


def _header(db, identifier):
    if not exists(db):
        return None
    return db.execute("SELECT context, last_turn FROM conversations WHERE id=?", (identifier,)).fetchone()


def revision(db, identifier):
    row = _header(db, identifier)
    return json.loads(row["context"]).get("_revision", row["last_turn"]) if row else None


def _published_text(payload):
    """V1 stores paragraphs. Only the release text is relevant to the read-only view."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        reply = payload.get("reply")
        if isinstance(reply, dict):
            paragraphs = reply.get("paragraphs") or []
            text = "\n".join(p["text"] for p in paragraphs if isinstance(p, dict) and isinstance(p.get("text"), str))
            if text:
                return text
        for key in ("reply", "answer", "text"):
            if isinstance(payload.get(key), str):
                return payload[key]
    return NO_TEXT


def _materials(metadata, files):
    if len(metadata) != len(files):
        raise ValueError("已保存会话的附件不完整。")
    items = []
    for meta, raw in zip(metadata, files):
        if meta["kind"] == "image":
            content = "data:image/png;base64," + b64encode(raw).decode("ascii")
        else:
            content = raw.decode("utf-8")
        items.append({**meta, "content": content})
    return items


def restore(db, identifier):
    """Read under the same transaction as the V3 lookup, including attachment bytes."""
    row = _header(db, identifier)
    if row is None:
        raise HistoryError(404, "会话不存在或临时会话已清除，请新建会话。")
    context = json.loads(row["context"])
    version = context.get("version")
    is_snapshot = version in SNAPSHOTS
    files = {}
    if is_snapshot:
        for item in db.execute("SELECT turn,content FROM attachments WHERE conversation_id=? ORDER BY turn,position",
                               (identifier,)):
            files.setdefault(item["turn"], []).append(item["content"])
    turns = []
    for record in db.execute("SELECT number,message,model_label,answer FROM turns WHERE conversation_id=? ORDER BY number",
                             (identifier,)):
        number = record["number"]
        payload = json.loads(record["answer"])
        if is_snapshot:
            # The V2 variants saved their complete published claims and follow-ups
            # in result.answer. Do not return draft, review or hidden state fields.
            result = payload["result"]
            answer = _published_text(result)
            materials = _materials(payload.get("materials", []), files.get(number, []))
            for source in result.get("state", {}).get("sources", []):
                if source.get("kind") == "web":
                    materials.append({k: source[k] for k in WEB_FIELDS if k in source})
            demo = payload.get("demo") is True
        else:
            answer = _published_text(payload)
            materials = []
            demo = False
        turns.append(dict(number=number, message=record["message"], model=record["model_label"],
                          mode="normal", demo=demo, materials=materials,
                          result={"status": "legacy", "answer": answer}))
    session = dict(id=identifier, revision=context.get("_revision", row["last_turn"]),
                   saved=True, legacy=True, turns=turns)
    if is_snapshot and version != "agent-v2":
        session["contract_version"] = version.removeprefix("agent-")
    return session


def delete(db, identifier, expected_revision):
    if expected_revision is None or revision(db, identifier) != expected_revision:
        raise HistoryError(409, CONVERSATION_CHANGED)
    db.execute("DELETE FROM attachments WHERE conversation_id=?", (identifier,))
    db.execute("DELETE FROM turns WHERE conversation_id=?", (identifier,))
    db.execute("DELETE FROM conversations WHERE id=?", (identifier,))
