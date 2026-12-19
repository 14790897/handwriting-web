# -*- coding: utf-8 -*-
"""2026-12-19：Word docx 文本提取包，按职责拆成小模块后由 app.py 统一导入。"""

from . import constants
from .altchunk import _docx_altchunk_lines
from .blocks import (
    _docx_block_lines,
    _docx_has_supported_content,
    _docx_has_visible_text,
    _docx_paragraph_parts,
    _docx_trim_blank_edges,
    _docx_unwrap_items,
)
from .extractor import (
    _docx_append_notes,
    _docx_needs_own_extractor,
    _docx_package_lines,
    read_docx,
)
from .html_chunk import _html_chunk_lines
from .limits import _DocxChunkResolver, _DocxLimitError, _DocxReadBudget
from .package import _DocxPackage
from .tables import _docx_emit_cell_items, _docx_emit_row_items, _docx_render_row
from .xml_utils import _decode_docx_chunk_text, _docx_parse_xml, _normalize_docx_root

__all__ = [
    "_DocxChunkResolver",
    "_DocxLimitError",
    "_DocxPackage",
    "_DocxReadBudget",
    "_decode_docx_chunk_text",
    "_docx_altchunk_lines",
    "_docx_append_notes",
    "_docx_block_lines",
    "_docx_emit_cell_items",
    "_docx_emit_row_items",
    "_docx_has_supported_content",
    "_docx_has_visible_text",
    "_docx_needs_own_extractor",
    "_docx_package_lines",
    "_docx_paragraph_parts",
    "_docx_parse_xml",
    "_docx_render_row",
    "_docx_trim_blank_edges",
    "_docx_unwrap_items",
    "_html_chunk_lines",
    "_normalize_docx_root",
    "read_docx",
]
