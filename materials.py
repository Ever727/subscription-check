"""Prepare text and attachment inputs without writing user material to disk."""

import base64
import binascii
import io
import re
import zipfile
from dataclasses import dataclass, replace
from pathlib import PurePath

from subscription import MAX_TEXT


MAX_FILES = 5
MAX_FILE_SIZE = 8 * 1024 * 1024
MAX_TOTAL_SIZE = 20 * 1024 * 1024
MAX_TEXT_FILE_CHARS = 20_000
MAX_MESSAGE_CHARS = 24_000
FILE_TYPES = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".pdf": ("file", "application/pdf"),
    ".docx": ("file", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".txt": ("text", "text/plain"),
    ".md": ("text", "text/plain"),
}


@dataclass(frozen=True)
class Material:
    id: str
    label: str
    kind: str
    content: str
    suffix: str = ""
    media_type: str = ""
    url: str = ""
    turn: int = 0


def read_text_file(raw):
    encodings = ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" not in text and text.strip():
            return text
    raise ValueError("文字附件为空或无法读取。请检查文件内容和编码。")


def matches_type(raw, suffix):
    if suffix == ".png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return raw.startswith(b"\xff\xd8\xff")
    if suffix == ".webp":
        return raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"
    if suffix == ".pdf":
        return b"%PDF-" in raw[:1024]
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as document:
                return {"[Content_Types].xml", "word/document.xml"}.issubset(document.namelist())
        except (zipfile.BadZipFile, UnicodeDecodeError):
            return False
    return False


def read_attachment(value, index, available_bytes):
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        raise ValueError("无法读取附件，请重新选择文件。")
    label = re.split(r"[/\\]", value["name"])[-1].strip()
    if not label or len(label) > 160:
        raise ValueError("请使用不超过 160 个字符的文件名。")
    suffix = PurePath(label).suffix.lower()
    if suffix not in FILE_TYPES:
        raise ValueError("支持 PNG、JPG、WebP、PDF、DOCX、TXT 和 Markdown。")
    encoded = value.get("data")
    limit = min(MAX_FILE_SIZE, available_bytes)
    if not isinstance(encoded, str) or not encoded or len(encoded) > 4 * ((limit + 2) // 3):
        raise ValueError("每个附件最多 8 MB，全部附件合计最多 20 MB。")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("附件编码有误，请重新选择文件。") from error
    if not 0 < len(raw) <= limit:
        raise ValueError("每个附件最多 8 MB，全部附件合计最多 20 MB。")

    kind, media_type = FILE_TYPES[suffix]
    if kind == "text":
        content = read_text_file(raw)
        if len(content) > MAX_TEXT_FILE_CHARS:
            raise ValueError("每个文字附件最多 20,000 字，请截取相关条款。")
    else:
        if not matches_type(raw, suffix):
            raise ValueError("附件内容与文件扩展名不符，请重新选择。")
        content = encoded
    return Material(f"F{index}", label, kind, content, suffix, media_type), len(raw)


def read_attachments(attachments):
    if not isinstance(attachments, list) or len(attachments) > MAX_FILES:
        raise ValueError(f"最多可以添加 {MAX_FILES} 个附件。")
    materials = []
    remaining_bytes = MAX_TOTAL_SIZE
    for index, value in enumerate(attachments, start=1):
        material, size = read_attachment(value, index, remaining_bytes)
        remaining_bytes -= size
        materials.append(material)
    return materials


def prepare_materials(data):
    materials = []
    for field, source_id, label in (("offer", "T1", "开通页面"), ("terms", "T2", "补充条款")):
        text = data.get(field, "")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ValueError("开通页面和补充条款各限 8000 字。")
        if text.strip():
            materials.append(Material(source_id, label, "text", text))
    return materials + read_attachments(data.get("attachments", []))


def prepare_turn(data, turn):
    message = data.get("message", "")
    if not isinstance(message, str) or len(message) > MAX_MESSAGE_CHARS:
        raise ValueError("每条消息最多 24,000 字，可以把较长条款作为文件添加。")
    materials = []
    if message.strip():
        materials.append(Material("T1", f"第 {turn} 条消息", "text", message, turn=turn))
    files = read_attachments(data.get("attachments", []))
    materials.extend(replace(item, turn=turn) for item in files)
    if not materials:
        raise ValueError("请发送一句话、订阅链接或附件。")
    return message, materials
