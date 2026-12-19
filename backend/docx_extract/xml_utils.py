# -*- coding: utf-8 -*-
"""2026-12-19：docx XML 安全解析、Strict 命名空间归一化与分片文本解码。"""

import re

from .constants import _M_NS, _R_NS, _STRICT_M_NS, _STRICT_R_NS, _STRICT_W_NS, _W_NS


def _docx_parse_xml(data):
    """2026-12-18：解析用户上传 docx 内的 XML，关闭实体解析与外部 DTD，防 XXE。"""
    from lxml import etree

    return etree.fromstring(
        data,
        etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True),
    )


def _normalize_docx_root(root):
    """2026-12-18：把 Strict OOXML 的 w / r / m 命名空间映射回 transitional。"""
    strict_w = "{%s}" % _STRICT_W_NS
    if not root.tag.startswith(strict_w):
        return False
    for prefix, target in (
        (strict_w, "{%s}" % _W_NS),
        ("{%s}" % _STRICT_R_NS, "{%s}" % _R_NS),
        ("{%s}" % _STRICT_M_NS, "{%s}" % _M_NS),
    ):
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            if element.tag.startswith(prefix):
                element.tag = target + element.tag[len(prefix):]
            for name in list(element.attrib):
                if name.startswith(prefix):
                    element.attrib[target + name[len(prefix):]] = element.attrib.pop(name)
    return True


def _decode_docx_chunk_text(data, charset=None):
    """2026-12-18：解码分片文本，优先识别 Unicode BOM，再试声明的 charset 与兼容编码。"""
    candidates = []
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        candidates.append("utf-32")
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")
    elif data.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    if charset:
        candidates.append(charset)
    match = re.search(rb"charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", data[:4096], re.I)
    if match:
        candidates.append(match.group(1).decode("ascii", "ignore"))
    candidates.extend(["utf-8", "gb18030"])
    seen = set()
    for encoding in candidates:
        if not encoding or encoding.lower() in seen:
            continue
        seen.add(encoding.lower())
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="ignore")
