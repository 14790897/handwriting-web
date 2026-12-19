# -*- coding: utf-8 -*-
"""2026-12-19：Word docx 文本提取统一模块。

从 ZIP + OPC 关系直接读取 docx，按实际渲染结果挑选 AlternateContent 分支，
提取正文、表格、文本框、隐藏容器、altChunk 分片与脚注尾注，并对展开体积、
嵌套深度和 HTML 渲染工作量做限制。app.py 只保留 pandoc 入口与上传接口。
"""

import io
import logging
import re
from email import message_from_bytes
from email.message import Message
from html.parser import HTMLParser

logger = logging.getLogger("app")

_MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_MC_ALTERNATE_CONTENT = "{%s}AlternateContent" % _MC_NS
_MC_CHOICE = "{%s}Choice" % _MC_NS
_MC_FALLBACK = "{%s}Fallback" % _MC_NS
_STRICT_W_NS = "http://purl.oclc.org/ooxml/wordprocessingml/main"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_STRICT_R_NS = "http://purl.oclc.org/ooxml/officeDocument/relationships"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_STRICT_M_NS = "http://purl.oclc.org/ooxml/officeDocument/math"
_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_MATH_TEXT = "{%s}t" % _M_NS


_DOCX_CHUNK_TYPE_BY_EXT = {
    "html": "text/html",
    "htm": "text/html",
    "xhtml": "application/xhtml+xml",
    "mht": "message/rfc822",
    "mhtml": "message/rfc822",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain",
}
_DOCX_EMBEDDED_DOCX_TYPES = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
)

# 2026-12-18：限制单个 docx 与内嵌 docx 展开后的读取量，挡住 ZIP 炸弹和过深嵌套
_DOCX_MAX_PART_BYTES = 32 * 1024 * 1024
_DOCX_MAX_TOTAL_BYTES = 128 * 1024 * 1024
_DOCX_MAX_NESTING_DEPTH = 5
# 2026-12-18：HTML 分片渲染同样来自上传文档，单独限制标签深度、节点数与累计渲染工作量
_DOCX_MAX_HTML_DEPTH = 512
_DOCX_MAX_HTML_NODES = 200000
_DOCX_MAX_HTML_WORK = 256 * 1024 * 1024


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


class _DocxLimitError(ValueError):
    """2026-12-18：docx 展开体积或嵌套深度超限（接口层转成受控 4xx）。"""

    def __init__(self, message, status_code=413):
        super().__init__(message)
        self.status_code = status_code


class _DocxReadBudget:
    """2026-12-18：主文档与内嵌 docx 分片共享的解压读取与 HTML 渲染预算。"""

    def __init__(self):
        self.max_part_bytes = _DOCX_MAX_PART_BYTES
        self.max_total_bytes = _DOCX_MAX_TOTAL_BYTES
        self.used = 0
        self.max_html_depth = _DOCX_MAX_HTML_DEPTH
        self.max_html_nodes = _DOCX_MAX_HTML_NODES
        self.max_html_work = _DOCX_MAX_HTML_WORK
        self.html_nodes = 0
        self.html_work = 0

    def charge_html_node(self):
        self.html_nodes += 1
        if self.html_nodes > self.max_html_nodes:
            raise _DocxLimitError("DOCX HTML content is too complex to process")

    def charge_html_work(self, amount):
        self.html_work += amount
        if self.html_work > self.max_html_work:
            raise _DocxLimitError("DOCX HTML content is too complex to process")

    def check_html_depth(self, depth):
        if depth > self.max_html_depth:
            raise _DocxLimitError(
                "DOCX HTML nesting is too deep to process", status_code=400
            )


class _DocxChunkResolver:
    """2026-12-18：绑定所属包、部件、读取预算与嵌套深度的 altChunk 解析器。"""

    def __init__(self, package, source_part):
        self.package = package
        self.source_part = source_part
        self.budget = package.budget
        self.depth = package.depth

    def __call__(self, rid):
        return self.package._resolve_chunk(self.source_part, rid)


class _DocxPackage:
    """2026-12-18：直接按 ZIP 与 OPC 关系文件读取 docx 包。

    python-docx 0.8.11 会把某些内嵌 altChunk（如 content type 为
    wordprocessingml.document.main+xml 的完整 docx）当主文档解析而直接打不开宿主，
    这里只按关系文件找主文档、脚注/尾注和 altChunk，分片始终保持为不透明字节。
    """

    def __init__(self, source, budget=None, depth=0):
        import zipfile

        self.budget = budget if budget is not None else _DocxReadBudget()
        self.depth = depth
        self._zip = zipfile.ZipFile(source)
        self._names = set(self._zip.namelist())
        # 2026-12-18：OPC 部件名大小写不敏感，按小写建索引再解析成包内实际名称
        self._lower_names = {name.lower(): name for name in self._names}
        self._rels_cache = {}
        try:
            self._content_types = self._read_content_types()
            self.main_part = self._find_main_part()
            root = _docx_parse_xml(self.read_part(self.main_part))
            _normalize_docx_root(root)
            self.body = root.find("{%s}body" % _W_NS)
            if self.body is None:
                raise ValueError("docx 主文档缺少 w:body")
        except Exception:
            self._zip.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._zip.close()

    def actual_part_name(self, part_name):
        if part_name in self._names:
            return part_name
        return self._lower_names.get(part_name.lower())

    def read_part(self, part_path):
        info = self._zip.getinfo(part_path)
        remaining = self.budget.max_total_bytes - self.budget.used
        if info.file_size > self.budget.max_part_bytes:
            raise _DocxLimitError("DOCX content is too large to process")
        if info.file_size > remaining:
            raise _DocxLimitError("DOCX expanded content is too large to process")
        limit = min(self.budget.max_part_bytes, remaining)
        chunks = []
        size = 0
        try:
            with self._zip.open(info) as stream:
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise _DocxLimitError("DOCX content is too large to process")
                    chunks.append(chunk)
        finally:
            # 2026-12-18：即使流在 CRC 校验等处抛错，也按准入 / 已产出字节扣减共享预算
            self.budget.used += min(limit, max(info.file_size, size))
        return b"".join(chunks)

    def _read_content_types(self):
        defaults = {}
        overrides = {}
        content_types_part = self.actual_part_name("[Content_Types].xml")
        if content_types_part is None:
            return defaults, overrides
        try:
            root = _docx_parse_xml(self.read_part(content_types_part))
        except _DocxLimitError:
            raise
        except Exception:
            return defaults, overrides
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            local = element.tag.rsplit("}", 1)[-1]
            if local == "Default":
                extension = (element.get("Extension") or "").lstrip(".").lower()
                content_type = element.get("ContentType")
                if extension and content_type:
                    defaults[extension] = content_type
            elif local == "Override":
                part_name = element.get("PartName") or ""
                content_type = element.get("ContentType")
                if part_name and content_type:
                    overrides[part_name.lstrip("/").lower()] = content_type
        return defaults, overrides

    def content_type_for(self, part_path):
        normalized = part_path.lstrip("/")
        declared = self._content_types[1].get(normalized.lower())
        if declared:
            return declared
        extension = normalized.rsplit(".", 1)[-1].lower() if "." in normalized else ""
        declared = self._content_types[0].get(extension)
        if declared:
            return declared
        return _DOCX_CHUNK_TYPE_BY_EXT.get(extension, "application/octet-stream")

    def _read_rels(self, part_path):
        import posixpath

        if part_path in self._rels_cache:
            return self._rels_cache[part_path]
        directory = posixpath.dirname(part_path)
        basename = posixpath.basename(part_path)
        if directory:
            rels_path = posixpath.join(directory, "_rels", basename + ".rels")
        else:
            rels_path = posixpath.join("_rels", basename + ".rels")
        rels = {}
        actual_rels = self.actual_part_name(rels_path)
        if actual_rels is not None:
            try:
                root = _docx_parse_xml(self.read_part(actual_rels))
                for element in root.iter():
                    if not isinstance(element.tag, str):
                        continue
                    if element.tag.rsplit("}", 1)[-1] != "Relationship":
                        continue
                    rid = element.get("Id")
                    target = element.get("Target")
                    if not rid or not target:
                        continue
                    if (element.get("TargetMode") or "").lower() == "external":
                        continue
                    if target.startswith("/"):
                        resolved = posixpath.normpath(target.lstrip("/"))
                    else:
                        resolved = posixpath.normpath(posixpath.join(directory, target))
                    rels[rid] = (element.get("Type") or "", resolved)
            except _DocxLimitError:
                raise
            except Exception:
                rels = {}
        self._rels_cache[part_path] = rels
        return rels

    def _find_main_part(self):
        import posixpath

        for rel_type, target in self._read_rels("").values():
            if rel_type.rsplit("/", 1)[-1] == "officeDocument":
                actual = self.actual_part_name(target)
                if actual is not None:
                    return actual
        fallback = posixpath.join("word", "document.xml")
        actual = self.actual_part_name(fallback)
        if actual is not None:
            return actual
        raise ValueError("docx 找不到主文档部件")

    def _resolve_chunk(self, source_part, rid):
        import zipfile
        import zlib

        rel = self._read_rels(source_part).get(rid)
        if rel is None:
            return None
        _, target = rel
        actual = self.actual_part_name(target)
        if actual is None:
            return None
        try:
            data = self.read_part(actual)
        except (zipfile.BadZipFile, zlib.error, OSError) as exc:
            # 2026-12-18：可选分片 ZIP 完整性损坏（含 BZIP2 抛出 OSError）按空分片处理，
            # 让渲染器继续尝试 Fallback；read_part 的 finally 已经扣过预算，超限错误不在此捕获
            logger.warning("docx 可选分片损坏，已按空内容处理: %s (%s)", actual, exc)
            return None
        return self.content_type_for(actual), data

    def resolver_for(self, source_part):
        return _DocxChunkResolver(self, source_part)

    def load_notes(self, kinds=None):
        """2026-12-18：读取脚注 / 尾注部件，返回 {kind: {id: (元素, 所属部件路径)}}。

        kinds 为 None 时读取两类；传入集合时只读被引用的注文部件，避免未引用的大部件触发限制或额外 IO。
        """
        import posixpath

        if kinds is None:
            wanted = {"footnote", "endnote"}
        elif isinstance(kinds, str):
            wanted = {kinds}
        else:
            wanted = set(kinds)
        notes = {"footnote": {}, "endnote": {}}
        main_dir = posixpath.dirname(self.main_part)
        main_rels = self._read_rels(self.main_part)
        for kind, suffix, tag in (
            ("footnote", "footnotes", "footnote"),
            ("endnote", "endnotes", "endnote"),
        ):
            if kind not in wanted:
                continue
            part_path = None
            for rel_type, target in main_rels.values():
                if rel_type.rsplit("/", 1)[-1] == suffix:
                    actual = self.actual_part_name(target)
                    if actual is not None:
                        part_path = actual
                        break
            if part_path is None:
                conventional = posixpath.join(main_dir, suffix + ".xml")
                part_path = self.actual_part_name(conventional)
            if part_path is None:
                continue
            try:
                root = _docx_parse_xml(self.read_part(part_path))
            except _DocxLimitError:
                raise
            except Exception:
                continue
            _normalize_docx_root(root)
            for element in root:
                if not isinstance(element.tag, str):
                    continue
                if element.tag != "{%s}%s" % (_W_NS, tag):
                    continue
                note_type = element.get("{%s}type" % _W_NS)
                if note_type is not None and note_type != "normal":
                    # 2026-12-18：separator / continuationSeparator 等占位注不是正文
                    continue
                note_id = element.get("{%s}id" % _W_NS)
                if note_id is not None:
                    notes[kind][note_id] = (element, part_path)
        return notes


void_tags = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
ignored_tags = {"script", "style", "head", "title", "noscript"}
block_tags = {
    "p",
    "div",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "pre",
    "blockquote",
    "section",
    "article",
    "header",
    "footer",
    "main",
    "aside",
    "ul",
    "ol",
    "dl",
    "dt",
    "dd",
    "figure",
    "figcaption",
    "address",
}
table_part_tags = {
    "td",
    "th",
    "tr",
    "thead",
    "tbody",
    "tfoot",
    "caption",
    "colgroup",
}


class TreeBuilder(HTMLParser):
    def __init__(self, budget):
        super().__init__(convert_charrefs=True)
        self.budget = budget
        self.root = {"tag": "#root", "children": []}
        self.stack = [self.root]
        # 2026-12-18：tag -> 仍在栈中的下标列表，避免未匹配结束标签反复扫描整个栈
        self.tag_positions = {}

    def _append(self, tag):
        self.budget.charge_html_node()
        node = {"tag": tag, "children": []}
        self.stack[-1]["children"].append(node)
        return node

    def _nearest(self, tags, lower_bound=0):
        best = -1
        for tag in tags:
            positions = self.tag_positions.get(tag)
            if not positions:
                continue
            index = positions[-1]
            if index >= lower_bound and index > best:
                best = index
        return best

    def _pop_to(self, index):
        for node in reversed(self.stack[index:]):
            tag = node["tag"]
            positions = self.tag_positions.get(tag)
            if positions:
                positions.pop()
        del self.stack[index:]

    def _push(self, tag):
        # 2026-12-18：栈深度包含 root，新标签深度等于当前栈长度
        self.budget.check_html_depth(len(self.stack))
        node = self._append(tag)
        self.stack.append(node)
        self.tag_positions.setdefault(tag, []).append(len(self.stack) - 1)
        return node

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("td", "th"):
            table_index = self._nearest({"table"})
            tr_index = self._nearest({"tr"}, table_index + 1)
            if tr_index != -1:
                # 2026-12-18：省略 </td> / </th> 时，新单元格开始即隐式结束上一个单元格
                self._pop_to(tr_index + 1)
        elif tag == "tr":
            table_index = self._nearest({"table"})
            tr_index = self._nearest({"tr"}, table_index + 1)
            if tr_index != -1:
                self._pop_to(tr_index)
        elif tag in ("thead", "tbody", "tfoot"):
            table_index = self._nearest({"table"})
            section_index = self._nearest(
                {"td", "th", "tr", "thead", "tbody", "tfoot"}, table_index + 1
            )
            if section_index != -1:
                self._pop_to(section_index)
        if tag in void_tags:
            self._append(tag)
        else:
            self._push(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in void_tags:
            return
        if tag in ("td", "th"):
            table_index = self._nearest({"table"})
            cell_index = self._nearest({"td", "th"}, table_index + 1)
            if cell_index != -1:
                self._pop_to(cell_index)
            return
        if tag == "tr":
            table_index = self._nearest({"table"})
            tr_index = self._nearest({"tr"}, table_index + 1)
            if tr_index != -1:
                self._pop_to(tr_index)
            return
        if tag == "table":
            table_index = self._nearest({"table"})
            if table_index != -1:
                self._pop_to(table_index)
            return
        if tag in ("thead", "tbody", "tfoot"):
            table_index = self._nearest({"table"})
            section_index = self._nearest({tag}, table_index + 1)
            if section_index != -1:
                self._pop_to(section_index)
            return
        positions = self.tag_positions.get(tag)
        if not positions:
            return
        self._pop_to(positions[-1])

    def handle_data(self, data):
        self.stack[-1]["children"].append(data)


def has_block_maps(root):
    # 2026-12-18：显式栈后序遍历，避免超深嵌套（如几千层 span/div）触发 RecursionError
    has_block = {}
    has_br = {}
    stack = [(root, False)]
    while stack:
        node, expanded = stack.pop()
        if isinstance(node, str):
            continue
        if expanded:
            has_block[id(node)] = any(
                not isinstance(child, str)
                and child["tag"] not in ignored_tags
                and child["tag"] != "br"
                and (
                    child["tag"] == "table"
                    or child["tag"] in block_tags
                    or child["tag"] in table_part_tags
                    or has_block.get(id(child), False)
                )
                for child in node["children"]
            )
            has_br[id(node)] = any(
                not isinstance(child, str)
                and child["tag"] not in ignored_tags
                and (
                    child["tag"] == "br"
                    or has_br.get(id(child), False)
                )
                for child in node["children"]
            )
            continue
        stack.append((node, True))
        for child in node["children"]:
            if not isinstance(child, str) and child["tag"] not in ignored_tags:
                stack.append((child, False))
    return has_block, has_br


def inline_text(node):
    parts = []
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            parts.append(current)
            continue
        for child in reversed(current["children"]):
            if isinstance(child, str):
                stack.append(child)
                continue
            tag = child["tag"]
            if tag in ignored_tags or tag == "table":
                continue
            if tag == "br":
                stack.append(" ")
            else:
                stack.append(child)
    return "".join(parts)


def table_rows(node):
    rows = []
    stack = list(reversed(node["children"]))
    while stack:
        child = stack.pop()
        if isinstance(child, str):
            continue
        tag = child["tag"]
        if (
            tag in ignored_tags
            or tag == "table"
            or tag in ("td", "th", "caption")
        ):
            continue
        if tag == "tr":
            rows.append(child)
            continue
        stack.extend(reversed(child["children"]))
    return rows


def table_cells(row):
    cells = []
    stack = list(reversed(row["children"]))
    while stack:
        child = stack.pop()
        if isinstance(child, str):
            continue
        tag = child["tag"]
        if tag in ("td", "th"):
            cells.append(child)
        elif tag not in ignored_tags and tag != "table":
            stack.extend(reversed(child["children"]))
    return cells


def parse_html(data, charset, budget):
    parser = TreeBuilder(budget)
    parser.feed(_decode_docx_chunk_text(data, charset))
    parser.close()
    has_block, has_br = has_block_maps(parser.root)
    return parser.root, has_block, has_br


def _html_chunk_lines(data, charset=None, budget=None):
    """2026-12-18：把 altChunk 的 HTML 分片转成文本行。

    先建一棵宽松的 DOM（补上省略的 </td> / </tr> / </table>），再遍历输出：
    块级标签断行，表格一行输出一行，单元格里的嵌套表格按多行单元格对齐，不会丢外层文字。
    HTML 标签深度、节点数和累计渲染工作量都受 budget 约束，超限抛 _DocxLimitError。
    """
    budget = budget if budget is not None else _DocxReadBudget()
    root, has_block, has_br = parse_html(data, charset, budget)
    result = []

    def new_sequence_frame(node, mode, out, buf=None, transparent=False):
        return {
            "type": "sequence",
            "children": node["children"],
            "idx": 0,
            "mode": mode,
            "out": out,
            "buf": [] if buf is None else buf,
            "transparent": transparent,
        }

    def flush_frame(frame):
        raw = "".join(frame["buf"])
        # 2026-12-18：拼接、空白归一化和后续表格复制都计入渲染工作量
        budget.charge_html_work(len(raw))
        text = " ".join(raw.split())
        if text:
            frame["out"].append(text)
        frame["buf"].clear()

    def new_table_frame(table, out):
        # 2026-12-18：表格标题（caption）单独输出在表格行之前，不并进单元格
        captions = [
            child
            for child in table["children"]
            if not isinstance(child, str) and child["tag"] == "caption"
        ]
        return {
            "type": "table",
            "out": out,
            "captions": captions,
            "caption_idx": 0,
            "rows": table_rows(table),
            "row_idx": 0,
            "cells": [],
            "cell_idx": 0,
            "cell_lines_list": [],
            "pending_cell_lines": None,
        }

    def emit_row_lines(table_frame):
        # 2026-12-18：按非空行号建桶，避免中间空行分配大量空列表；按列顺序收集，保持对齐
        buckets = {}
        for cell in table_frame["cell_lines_list"]:
            for index, line in enumerate(cell):
                if line:
                    buckets.setdefault(index, []).append(line)
        for index in sorted(buckets):
            bucket = buckets[index]
            if len(bucket) == 1:
                table_frame["out"].append(bucket[0])
            else:
                line = " ".join(bucket)
                budget.charge_html_work(len(line))
                table_frame["out"].append(line)

    # 2026-12-18：用显式帧栈代替递归渲染，保留块级断行、嵌套表格按行对齐和单元格内换行
    frames = [new_sequence_frame(root, "blocks", result)]
    while frames:
        frame = frames[-1]
        if frame["type"] == "sequence":
            if frame["idx"] >= len(frame["children"]):
                if not frame["transparent"]:
                    flush_frame(frame)
                frames.pop()
                continue
            child = frame["children"][frame["idx"]]
            frame["idx"] += 1
            if isinstance(child, str):
                budget.charge_html_work(len(child))
                frame["buf"].append(child)
                continue
            tag = child["tag"]
            if tag in ignored_tags:
                continue
            if tag == "br":
                if frame["mode"] == "cell":
                    budget.charge_html_work(1)
                    frame["buf"].append(" ")
                else:
                    flush_frame(frame)
                continue
            if tag == "table":
                flush_frame(frame)
                frames.append(new_table_frame(child, frame["out"]))
                continue
            if tag in block_tags or tag in table_part_tags:
                flush_frame(frame)
                frames.append(new_sequence_frame(child, frame["mode"], frame["out"]))
                continue
            if frame["mode"] == "blocks" and (
                has_block.get(id(child), False) or has_br.get(id(child), False)
            ):
                # 2026-12-18：块级模式下的内联包装共用父缓冲区，块和 <br> 自己触发换行，
                # 不在包装边界额外断开，保留 A<a>X<br><div>Z</div>Y</a>B 的 AX / Z / YB
                frames.append(
                    new_sequence_frame(
                        child,
                        frame["mode"],
                        frame["out"],
                        buf=frame["buf"],
                        transparent=True,
                    )
                )
                continue
            if frame["mode"] == "cell" and has_block.get(id(child), False):
                flush_frame(frame)
                frames.append(new_sequence_frame(child, frame["mode"], frame["out"]))
                continue
            inline = inline_text(child)
            budget.charge_html_work(len(inline))
            frame["buf"].append(inline)
            continue

        if frame["pending_cell_lines"] is not None:
            frame["cell_lines_list"].append(frame["pending_cell_lines"])
            frame["pending_cell_lines"] = None
            frame["cell_idx"] += 1
        if frame["caption_idx"] < len(frame["captions"]):
            caption = frame["captions"][frame["caption_idx"]]
            frame["caption_idx"] += 1
            frames.append(new_sequence_frame(caption, "cell", frame["out"]))
            continue
        if frame["row_idx"] >= len(frame["rows"]):
            frames.pop()
            continue
        if not frame["cells"]:
            frame["cells"] = table_cells(frame["rows"][frame["row_idx"]])
            frame["cell_idx"] = 0
            frame["cell_lines_list"] = []
            if not frame["cells"]:
                frame["row_idx"] += 1
                continue
        if frame["cell_idx"] < len(frame["cells"]):
            cell = frame["cells"][frame["cell_idx"]]
            cell_lines = []
            frame["pending_cell_lines"] = cell_lines
            frames.append(new_sequence_frame(cell, "cell", cell_lines))
            continue
        emit_row_lines(frame)
        frame["row_idx"] += 1
        frame["cells"] = []
        frame["cell_idx"] = 0
        frame["cell_lines_list"] = []
        frame["pending_cell_lines"] = None

    return result


def _docx_altchunk_lines(alt_chunk, lines, resolve_chunk):
    """2026-12-18：读 w:altChunk 引用的分片：HTML / MHT / 内嵌 docx / 纯文本。"""
    rid = alt_chunk.get("{%s}id" % _R_NS)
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
    elif media_type in _DOCX_EMBEDDED_DOCX_TYPES:
        resolver = resolve_chunk
        depth = getattr(resolver, "depth", 0) + 1
        if depth > _DOCX_MAX_NESTING_DEPTH:
            raise _DocxLimitError(
                "DOCX nested content is too deep to process", status_code=400
            )
        try:
            with _DocxPackage(io.BytesIO(blob), budget=budget, depth=depth) as embedded:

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


def _docx_paragraph_parts(paragraph, resolve_chunk=None, refs=None):
    """2026-12-18：取段落正文文字与已渲染的文本框行。

    文本框内容按实际渲染结果判断是否非空，mc:AlternateContent 只选第一个有非空输出
    （文本 / 注文引用 / 文本框行）的分支；选中分支的文本框行直接复用，分片只读一次。
    refs 不为 None 时，把选中内容里的脚注 / 尾注引用按顺序追加进去。
    """
    from docx.oxml.ns import qn

    skipped = {
        qn(tag)
        for tag in (
            "w:del",
            "w:moveFrom",
            "w:sdtPr",
            "w:pPr",
            "w:rPr",
            "w:rt",
        )
    }
    ref_tags = {
        qn("w:footnoteReference"): "footnote",
        qn("w:endnoteReference"): "endnote",
    }

    def evaluate(container):
        text_parts = []
        boxes = []
        found_refs = []

        def merge(result):
            text, result_boxes, result_refs = result
            text_parts.append(text)
            boxes.extend(result_boxes)
            found_refs.extend(result_refs)

        for child in container:
            tag = child.tag
            if tag in skipped:
                continue
            if tag == qn("w:t"):
                text_parts.append(child.text or "")
            elif tag == qn("w:tab"):
                text_parts.append(" ")
            elif tag in (qn("w:br"), qn("w:cr")):
                text_parts.append("\n")
            elif tag == qn("w:noBreakHyphen"):
                text_parts.append("-")
            elif tag == qn("w:txbxContent"):
                box_lines = []
                _docx_block_lines(child, box_lines, resolve_chunk, found_refs)
                _docx_trim_blank_edges(box_lines)
                boxes.append(box_lines)
            elif tag in ref_tags:
                note_id = child.get(qn("w:id"))
                if note_id is not None:
                    found_refs.append((ref_tags[tag], note_id))
            elif tag == _MC_ALTERNATE_CONTENT:
                branches = [
                    branch
                    for branch in list(child)
                    if branch.tag in (_MC_CHOICE, _MC_FALLBACK)
                ]
                chosen = None
                blank_candidate = None
                for branch in branches:
                    # 2026-12-18：按实际渲染输出判断分支是否非空，空的文本框 / 空白分片让 Fallback 胜出
                    candidate = evaluate(branch)
                    text, candidate_boxes, candidate_refs = candidate
                    if (
                        text.strip()
                        or candidate_refs
                        or any(
                            any(line.strip() for line in box)
                            for box in candidate_boxes
                        )
                    ):
                        chosen = candidate
                        break
                    if blank_candidate is None and (candidate_boxes or candidate_refs):
                        blank_candidate = candidate
                if chosen is None:
                    chosen = blank_candidate
                if chosen is not None:
                    merge(chosen)
            elif tag == _MATH_TEXT:
                # OMML 公式文字（m:t）不在 w:r 里，但走了自有提取器时不该丢掉
                text_parts.append(child.text or "")
            else:
                merge(evaluate(child))
        return "".join(text_parts), boxes, found_refs

    text, boxes, found_refs = evaluate(paragraph)
    if refs is not None:
        refs.extend(found_refs)
    return text, boxes


def _docx_has_visible_text(node, skip_fallback=True):
    """2026-12-18：节点子树里是否有非空白正文（跳过删除修订；默认也跳过 mc:Fallback 副本）"""
    from docx.oxml.ns import qn

    skipped = {qn("w:del"), qn("w:moveFrom")}
    if skip_fallback:
        skipped.add(_MC_FALLBACK)
    pending = [node]
    while pending:
        current = pending.pop()
        if current.tag in skipped:
            continue
        if (
            current.tag in (qn("w:t"), _MATH_TEXT)
            and current.text
            and current.text.strip()
        ):
            return True
        if current.tag == qn("w:noBreakHyphen"):
            return True
        pending.extend(current)
    return False


def _docx_has_supported_content(node):
    """2026-12-18：分支里是否有会被自有提取器输出的内容（可见正文 / altChunk / 注文引用）。"""
    from docx.oxml.ns import qn

    if _docx_has_visible_text(node, skip_fallback=False):
        return True
    skipped = {qn("w:del"), qn("w:moveFrom")}
    # 2026-12-18：表格本身不算输出——空的嵌套 w:tbl 会让行/格 AlternateContent 选中空 Choice、
    # 遮住有文字的 Fallback；表格里的可见文字、注文引用或 altChunk 会被上面的检查命中
    content_tags = {
        qn("w:altChunk"),
        qn("w:footnoteReference"),
        qn("w:endnoteReference"),
    }
    pending = [node]
    while pending:
        current = pending.pop()
        if current.tag in skipped:
            continue
        if current.tag in content_tags:
            return True
        pending.extend(current)
    return False


def _docx_unwrap_items(container, tag):
    """2026-12-18：按文档顺序取出 container 下的 tag 元素与 AlternateContent 候选组。"""
    from docx.oxml.ns import qn

    for child in container:
        if child.tag == tag:
            yield child
        elif child.tag == qn("w:sdt"):
            # 内容控件不只能包正文，也能包整行（w:sdtRow）或整格（w:sdtCell）
            sdt_content = child.find(qn("w:sdtContent"))
            if sdt_content is not None:
                yield from _docx_unwrap_items(sdt_content, tag)
        elif child.tag in (qn("w:customXml"), qn("w:ins"), qn("w:moveTo")):
            # customXml 也可能把整行 / 整格包起来，不拆开的话表格会整块消失
            yield from _docx_unwrap_items(child, tag)
        elif child.tag in (qn("w:del"), qn("w:moveFrom")):
            continue
        elif child.tag == _MC_ALTERNATE_CONTENT:
            branches = []
            for branch in list(child):
                if branch.tag not in (_MC_CHOICE, _MC_FALLBACK):
                    continue
                items = list(_docx_unwrap_items(branch, tag))
                if items:
                    branches.append(items)
            if branches:
                yield ("alternate", branches)


def _docx_trim_blank_edges(lines):
    """2026-12-18：去掉首尾空白行并保留中间空行，一次切片代替反复 pop(0)。"""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    if start or end < len(lines):
        lines[:] = lines[start:end]


def _docx_block_lines(container, lines, resolve_chunk=None, refs=None):
    """2026-12-18：按文档顺序收集段落与表格，表格的一行输出成一行文字。"""
    from docx.oxml.ns import qn

    for child in container:
        if child.tag == qn("w:p"):
            paragraph_text, textbox_blocks = _docx_paragraph_parts(
                child, resolve_chunk, refs
            )
            # 只承载文本框的段落本身是空的，别再额外输出一个空行
            if paragraph_text or not textbox_blocks:
                lines.append(paragraph_text)
            for textbox_lines in textbox_blocks:
                lines.extend(textbox_lines)
        elif child.tag == qn("w:sdt"):
            # 块级内容控件会把段落、表格整个包进 w:sdtContent
            sdt_content = child.find(qn("w:sdtContent"))
            if sdt_content is not None:
                _docx_block_lines(sdt_content, lines, resolve_chunk, refs)
        elif child.tag in (qn("w:customXml"), qn("w:ins"), qn("w:moveTo")):
            # 透明容器：里面的段落 / 表格照常读；w:del / w:moveFrom 不在这里，整块跳过
            _docx_block_lines(child, lines, resolve_chunk, refs)
        elif child.tag == _MC_ALTERNATE_CONTENT:
            # 块级 AlternateContent 在不同版本里存不同写法，取第一个有正文的分支
            for branch in list(child):
                if branch.tag not in (_MC_CHOICE, _MC_FALLBACK):
                    continue
                branch_lines = []
                branch_refs = []
                _docx_block_lines(branch, branch_lines, resolve_chunk, branch_refs)
                # 2026-12-18：只有注文引用、没有文字的块级分支同样算有效输出
                if any(line.strip() for line in branch_lines) or branch_refs:
                    lines.extend(branch_lines)
                    if refs is not None:
                        refs.extend(branch_refs)
                    break
        elif child.tag == qn("w:altChunk"):
            # 2026-12-18：有些报表/导出系统把正文和表格挂在分片里，document.xml 只有空节点
            _docx_altchunk_lines(child, lines, resolve_chunk)
        elif child.tag == qn("w:tbl"):
            # 这里直接按 tc 取单元格，不用 python-docx 的 row.cells：
            # 它会把横向合并的格子重复返回，而竖向合并的续格带着空文字也照样返回
            _docx_emit_row_items(
                _docx_unwrap_items(child, qn("w:tr")), lines, resolve_chunk, refs
            )


def _docx_emit_cell_items(items, cell_lines_list, resolve_chunk, refs):
    """2026-12-18：渲染一行里的单元格；AlternateContent 按渲染结果选分支并复用输出。"""
    from docx.oxml.ns import qn

    for item in items:
        if isinstance(item, tuple):
            chosen = None
            blank_candidate = None
            for branch_items in item[1]:
                branch_cells = []
                branch_refs = []
                _docx_emit_cell_items(
                    branch_items, branch_cells, resolve_chunk, branch_refs
                )
                # 2026-12-18：空表格 / 空白 altChunk 输出为空时不选 Choice，Fallback 有机会胜出
                if any(branch_cells) or branch_refs:
                    chosen = (branch_cells, branch_refs)
                    break
                if blank_candidate is None and branch_cells:
                    blank_candidate = (branch_cells, branch_refs)
            if chosen is None:
                chosen = blank_candidate
            if chosen is not None:
                cell_lines_list.extend(chosen[0])
                if refs is not None:
                    refs.extend(chosen[1])
            continue
        tc = item
        tc_pr = tc.find(qn("w:tcPr"))
        v_merge = tc_pr.find(qn("w:vMerge")) if tc_pr is not None else None
        # w:vMerge 不写 val 时默认就是 continue（竖向合并的续格），跳过它免得每行重复一遍
        if (
            v_merge is not None
            and v_merge.get(qn("w:val"), "continue") == "continue"
        ):
            continue
        cell_lines = []
        _docx_block_lines(tc, cell_lines, resolve_chunk, refs)
        # 单元格里可能有多个段落、段内换行或嵌套表格的几行：逐行保留，
        # 再由行渲染按行号把各列拼起来，行不会挤成一行
        cell_lines = [
            part.strip() for line in cell_lines for part in line.split("\n")
        ]
        # 连续换行会在中间留下空行，它是列对齐的占位，不能丢；
        # 只有首尾的空行去掉，免得单元格开头/结尾的空段落把整行推偏
        _docx_trim_blank_edges(cell_lines)
        cell_lines_list.append(cell_lines)

def _docx_render_row(tr, lines, resolve_chunk, refs):
    from docx.oxml.ns import qn

    cell_lines_list = []
    _docx_emit_cell_items(
        _docx_unwrap_items(tr, qn("w:tc")), cell_lines_list, resolve_chunk, refs
    )
    # 2026-12-18：按非空行号建桶收集，保持列顺序和中间空行对齐；空白只跳过不占桶
    buckets = {}
    for cell in cell_lines_list:
        for index, part in enumerate(cell):
            if part:
                buckets.setdefault(index, []).append(part)
    for index in sorted(buckets):
        lines.append(" ".join(buckets[index]))

def _docx_emit_row_items(items, lines, resolve_chunk, refs):
    """2026-12-18：渲染表格行；AlternateContent 用候选行的实际输出选分支并复用。"""
    for item in items:
        if isinstance(item, tuple):
            chosen = None
            blank_candidate = None
            for branch_items in item[1]:
                branch_lines = []
                branch_refs = []
                _docx_emit_row_items(
                    branch_items, branch_lines, resolve_chunk, branch_refs
                )
                if any(line.strip() for line in branch_lines) or branch_refs:
                    chosen = (branch_lines, branch_refs)
                    break
                if blank_candidate is None:
                    blank_candidate = (branch_lines, branch_refs)
            if chosen is None:
                chosen = blank_candidate
            if chosen is not None:
                lines.extend(chosen[0])
                if refs is not None:
                    refs.extend(chosen[1])
            continue
        _docx_render_row(item, lines, resolve_chunk, refs)


def _docx_append_notes(package, lines, refs):
    """2026-12-18：按正文提取时收集到的引用顺序补上脚注 / 尾注文字。"""
    if not refs:
        return
    notes = package.load_notes({kind for kind, _ in refs})
    if not notes["footnote"] and not notes["endnote"]:
        return
    counters = {"footnote": 0, "endnote": 0}
    seen = {"footnote": set(), "endnote": set()}
    for kind, note_id in refs:
        entry = notes[kind].get(note_id)
        if entry is None or note_id in seen[kind]:
            continue
        seen[kind].add(note_id)
        element, note_part = entry
        counters[kind] += 1
        note_lines = []
        _docx_block_lines(element, note_lines, package.resolver_for(note_part))
        _docx_trim_blank_edges(note_lines)
        if not note_lines:
            continue
        lines.append("[%d] %s" % (counters[kind], note_lines[0]))
        lines.extend(note_lines[1:])


def _docx_package_lines(package):
    """2026-12-18：提取一个 docx 包（含其脚注 / 尾注）的文本行。"""
    lines = []
    refs = []
    _docx_block_lines(
        package.body, lines, package.resolver_for(package.main_part), refs
    )
    _docx_append_notes(package, lines, refs)
    return lines


def read_docx(file_path):
    # 必须保留段落换行：正文里的 "---"（分页）与 ">>>"（右对齐）是按行匹配的标记，
    # 用空格拼接会把整篇压成一行，标记永远不生效，而且不会报任何错
    with _DocxPackage(file_path) as package:
        return "\n".join(_docx_package_lines(package))


def _docx_needs_own_extractor(file_path):
    """2026-12-18：判断是否需要绕过 pandoc；mc:AlternateContent 只看会选中的分支。"""
    from docx.oxml.ns import qn

    p_tag = qn("w:p")
    tbl_tag = qn("w:tbl")
    altchunk_tag = qn("w:altChunk")
    txbx_tag = qn("w:txbxContent")
    custom_tag = qn("w:customXml")
    fld_tag = qn("w:fldSimple")
    block_changes = (qn("w:ins"), qn("w:moveTo"))
    skipped = {qn("w:del"), qn("w:moveFrom")}
    ref_tags = {
        qn("w:footnoteReference"): "footnote",
        qn("w:endnoteReference"): "endnote",
    }

    def chosen_alternate(ac):
        branches = [
            branch
            for branch in list(ac)
            if branch.tag in (_MC_CHOICE, _MC_FALLBACK)
        ]
        for branch in branches:
            if _docx_has_supported_content(branch):
                return branch
        return branches[0] if branches else None

    with _DocxPackage(file_path) as package:

        def walk(node, refs=None):
            for child in node:
                if child.tag in skipped:
                    continue
                if child.tag in ref_tags:
                    if refs is not None:
                        note_id = child.get(qn("w:id"))
                        if note_id is not None:
                            refs.append((ref_tags[child.tag], note_id))
                    continue
                if child.tag in (tbl_tag, altchunk_tag):
                    return True
                if child.tag == _MC_ALTERNATE_CONTENT:
                    # 2026-12-18：只检查会选中的分支（如 Choice 为空、Fallback 里的 altChunk），
                    # 未选中的兼容副本不能影响普通文档继续走 pandoc
                    branch = chosen_alternate(child)
                    if branch is None:
                        continue
                    if _docx_has_supported_content(branch):
                        return True
                    if walk(branch, refs):
                        return True
                    continue
                if child.tag == txbx_tag:
                    # 2026-12-18：空的装饰文本框没有正文，仍然交给 pandoc 处理，
                    # 免得白白丢掉列表符号等格式；删除修订里的文字也不算
                    if _docx_has_supported_content(child):
                        return True
                    continue
                if child.tag == custom_tag and _docx_has_supported_content(child):
                    return True
                if child.tag == fld_tag and _docx_has_supported_content(child):
                    return True
                if child.tag in block_changes and (
                    next(child.iter(p_tag), None) is not None
                    or next(child.iter(tbl_tag), None) is not None
                ):
                    # 2026-12-18：块级修订插入/移动 pandoc 会把整段丢掉；行内 w:ins 它自己能读
                    return True
                if walk(child, refs):
                    return True
            return False

        body_refs = []
        if walk(package.body, body_refs):
            return True
        if not body_refs:
            return False
        # 2026-12-18：正文只引用普通脚注 / 尾注时 body 可能看起来不需要自有提取器，
        # 但注文里的 altChunk / 表格等结构 pandoc 也会丢，需要按引用检查注文部件
        notes = package.load_notes({kind for kind, _ in body_refs})
        checked = set()
        for kind, note_id in body_refs:
            key = (kind, note_id)
            if key in checked:
                continue
            checked.add(key)
            entry = notes[kind].get(note_id)
            if entry is None:
                continue
            element, _ = entry
            if walk(element):
                return True
        return False
