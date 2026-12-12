"""Bounded, task-local source text and user wording for follow-up questions."""

from dataclasses import asdict, replace
import unicodedata

from materials import Material
from web_evidence import MAX_WEB_CHARS, MAX_WEB_PAGES
from web_selection import select_evidence

MAX_USER_TURNS = 4
MAX_USER_CHARS = 12000


def input_context(previous, data):
    def name(value):
        return "".join(unicodedata.normalize("NFKC", value).casefold().split())
    old = previous.get("scope", {})
    changed = any(value and old.get(key) and name(value) != name(old[key])
                  for key, value in data.get("scope", {}).items())
    return {} if data.get("update_kind") == "new_task" or changed else previous


def public_materials(context):
    return [Material(**item) for item in context.get("public_materials", [])]


def remember_public_materials(context, new=()):
    """Keep actual fetched text, not snippets or model-written summaries.

    Distinct versions of a URL remain separate evidence. Limits apply to the
    whole task; originals also remain in their conversation's search records.
    """
    result, seen, remaining = [], set(), MAX_WEB_CHARS
    incoming = [replace(m, id=f"H{m.turn}_{m.id}") for m in new]
    for material in incoming + public_materials(context):
        key = material.url, material.content
        if key in seen or len(result) >= MAX_WEB_PAGES or remaining <= 0:
            continue
        seen.add(key)
        material = replace(material, content=material.content[:remaining])
        result.append(asdict(material))
        remaining -= len(material.content)
    return result


def followup_materials(context, question):
    materials = public_materials(context)
    if not materials:
        return []
    selected, _ = select_evidence(materials, question, context.get("focus", "overview"))
    return selected


def remember_user_messages(context, message, turn, kind):
    # A correction/result uses the evidence review path. Do not reintroduce
    # superseded account observations via a parallel raw-history channel.
    if kind in ("correction", "result"):
        return []
    history = list(context.get("user_messages", []))
    if message.strip():
        history.append({"turn": turn, "text": message})
    kept, remaining = [], MAX_USER_CHARS
    for item in reversed(history):
        if len(kept) >= MAX_USER_TURNS or len(item["text"]) > remaining:
            break  # Never silently cut a negation, qualifier or correction.
        kept.append(item)
        remaining -= len(item["text"])
    return list(reversed(kept))
