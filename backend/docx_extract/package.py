# -*- coding: utf-8 -*-
"""2026-12-19：按 ZIP + OPC 关系直接读取 docx 包，避免 python-docx 解析宿主包的限制。"""

import logging

from .constants import _DOCX_CHUNK_TYPE_BY_EXT, _W_NS
from .limits import _DocxChunkResolver, _DocxLimitError, _DocxReadBudget
from .xml_utils import _docx_parse_xml, _normalize_docx_root

logger = logging.getLogger("app")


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
