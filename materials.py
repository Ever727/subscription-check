"""Validate attachment inputs and prepare materials for analysis."""

import base64
import binascii
import io
import re
import zipfile
from dataclasses import dataclass, replace
from pathlib import PurePath
from xml.etree import ElementTree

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
        # A flattened canvas export has no editable layers, textual metadata
        # or appended original. Pixel redaction itself is checked by the user.
        if not raw.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
            return False
        if not 0 < int.from_bytes(raw[16:20], "big") * int.from_bytes(raw[20:24], "big") <= 40_000_000:
            return False
        pos = 8
        pixels = False
        while pos + 12 <= len(raw):
            size = int.from_bytes(raw[pos:pos + 4], "big")
            kind = raw[pos + 4:pos + 8]
            end = pos + 12 + size
            if end > len(raw) or kind in (b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"acTL"):
                return False
            if binascii.crc32(raw[pos + 4:end - 4]) != int.from_bytes(raw[end - 4:end], "big"):
                return False
            if kind == b"IDAT":
                pixels = True
            if kind == b"IEND":
                return pixels and not size and end == len(raw)
            pos = end
        return False
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as document:
                return {"[Content_Types].xml", "word/document.xml"}.issubset(document.namelist())
        except (zipfile.BadZipFile, UnicodeDecodeError):
            return False
    return False


def word_text(file_data):
    """Read paragraphs and table text for Chat Completions endpoints."""
    try:
        encoded = file_data.split(",", 1)[1]
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as document:
            member = document.getinfo("word/document.xml")
            if member.file_size > 2 * 1024 * 1024:
                raise ValueError("Word 正文过长，请截取订阅相关条款。")
            xml = document.read(member)
        text_xml = xml.decode("utf-16" if xml.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        if "<!DOCTYPE" in text_xml.upper() or "<!ENTITY" in text_xml.upper():
            raise ValueError("请将 Word 另存为标准 DOCX 后重试。")
        root = ElementTree.fromstring(text_xml)
    except (IndexError, zipfile.BadZipFile, KeyError, RuntimeError, UnicodeError, ElementTree.ParseError) as error:
        raise ValueError("这个 Word 文件的正文无法读取。") from error
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    text = "\n".join("".join(run.text or "" for run in paragraph.iter(namespace + "t")) for paragraph in root.iter(namespace + "p"))
    if not text.strip():
        raise ValueError("这个 Word 文件没有可读取的正文。如果条款在截图里，请直接发送图片。")
    if len(text) > MAX_TEXT_FILE_CHARS:
        raise ValueError("Word 正文超过 20,000 字，请截取订阅相关条款。")
    return text


def read_attachment(value, index, available_bytes):
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        raise ValueError("无法读取附件，请重新选择文件。")
    label = re.split(r"[/\\]", value["name"])[-1].strip()
    if not label or len(label) > 160:
        raise ValueError("请使用不超过 160 个字符的文件名。")
    suffix = PurePath(label).suffix.lower()
    # FILE_TYPES also describes attachments in read-only V1 history.
    if suffix not in (".png", ".docx", ".txt", ".md"):
        raise ValueError("请在浏览器中将图片或 PDF 选页处理为 PNG。文字支持 DOCX、TXT 和 Markdown。")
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
    if suffix != ".png" and b"%PDF-" in raw[:1024]:
        raise ValueError("请先在浏览器选择 PDF 页并处理为图片。")
    if kind == "text":
        content = read_text_file(raw)
        if len(content) > MAX_TEXT_FILE_CHARS:
            raise ValueError("每个文字附件最多 20,000 字，请截取相关条款。")
    else:
        if not matches_type(raw, suffix):
            raise ValueError("附件内容与文件扩展名不符，请重新选择。")
        content = encoded
    return Material(f"F{index}", f"attachment-{index}{suffix}", kind, content, suffix, media_type), raw


def read_attachments(attachments):
    if not isinstance(attachments, list) or len(attachments) > MAX_FILES:
        raise ValueError(f"最多可以添加 {MAX_FILES} 个附件。")
    files = []
    remaining_bytes = MAX_TOTAL_SIZE
    for index, value in enumerate(attachments, start=1):
        material, raw = read_attachment(value, index, remaining_bytes)
        remaining_bytes -= len(raw)
        files.append((material, raw))
    return files


def prepare_turn(data, turn):
    message = data.get("message", "")
    if not isinstance(message, str) or len(message) > MAX_MESSAGE_CHARS:
        raise ValueError("每条消息最多 24,000 字，可以把较长条款作为文件添加。")
    materials = []
    if message.strip():
        materials.append(Material("T1", f"第 {turn} 条消息", "text", message, turn=turn))
    files = read_attachments(data.get("attachments", []))
    materials.extend(replace(item, turn=turn) for item, _ in files)
    if not materials:
        raise ValueError("请发送一句话、订阅链接或附件。")
    return message, materials, files


def preview_materials(data):
    """Construct the only representations permitted in V2 history and model calls."""
    message, _, files = prepare_turn(data, 1)
    result = []
    for (item, _), upload in zip(files, data.get("attachments", [])):
        page = upload.get("page")
        if page is not None and (type(page) is not int or not 1 <= page <= 1_000_000 or item.suffix != ".png"):
            raise ValueError("请核对所选 PDF 的原始页码。")
        value = {"label": item.label, "kind": item.kind, "content": item.content}
        if item.suffix == ".docx":
            value.update(kind="text", content=word_text(f"data:{item.media_type};base64,{item.content}"))
        elif item.suffix == ".png":
            value.update(content="data:image/png;base64," + item.content)
            if page is not None:
                value.update(page=page)
        result.append(value)
    return message, result
