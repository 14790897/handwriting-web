# -*- coding: utf-8 -*-
"""2026-12-19：读取 w:altChunk 引用的 HTML / MHT / 内嵌 docx / 纯文本分片。"""

import io
import logging
from email import message_from_bytes
from email.message import Message

from . import constants
from .html_chunk import _html_chunk_lines
from .limits import _DocxLimitError
from .package import _DocxPackage
from .xml_utils import _decode_docx_chunk_text

logger = logging.getLogger("app")


def _docx_altchunk_lines(alt_chunk, lines, resolve_chunk):
    """2026-12-18：读 w:altChunk 引用的分片：HTML / MHT / 内嵌 docx / 纯文本。"""
    rid = alt_chunk.get("{%s}id" % constants._R_NS)
    chunk = resolve_chunk(rid) if rid and resolve_chunk else None
    if not chunk:
        return
    content_type, blob = chunk
    budget = getattr(resolve_chunk, "budget", None)
    # 2026-12-18：ContentType 可能带参数（如 charset=utf-16），按 MIME 头解析出媒体类型和字符集
    mime = Message()
    if content_type:
        mime["content-type"] = content_type
        media_type = mime.get_content_type().lower()
        charset = mime.get_content_charset()
    else:
        media_type = ""
        charset = None
    if media_type in ("text/html", "application/xhtml+xml"):
        lines.extend(_html_chunk_lines(blob, charset, budget=budget))
    elif media_type in constants._DOCX_EMBEDDED_DOCX_TYPES:
        resolver = resolve_chunk
        depth = getattr(resolver, "depth", 0) + 1
        if depth > constants._DOCX_MAX_NESTING_DEPTH:
            raise _DocxLimitError(
                "DOCX nested content is too deep to process", status_code=400
            )
        try:
            with _DocxPackage(io.BytesIO(blob), budget=budget, depth=depth) as embedded:
                from .extractor import _docx_package_lines

                lines.extend(_docx_package_lines(embedded))
        except _DocxLimitError:
            raise
        except Exception as exc:  # noqa: BLE001 单个分片损坏不应让整篇提取失败
            logger.warning("docx 内嵌 altChunk 分片解析失败，已跳过: %s", exc)
    elif media_type in ("message/rfc822", "multipart/related"):
        message = message_from_bytes(blob)
        for part in message.walk():
            if part.get_content_type() != "text/html":
                continue
            payload = part.get_payload(decode=True) or b""
            lines.extend(
                _html_chunk_lines(payload, part.get_content_charset(), budget=budget)
            )
            return
    elif media_type.startswith("text/plain"):
        lines.extend(_decode_docx_chunk_text(blob, charset).splitlines())
