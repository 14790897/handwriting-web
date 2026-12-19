# -*- coding: utf-8 -*-
"""2026-12-19：docx 读取/HTML 渲染共享预算与 altChunk 解析器。"""

from . import constants


class _DocxLimitError(ValueError):
    """2026-12-18：docx 展开体积或嵌套深度超限（接口层转成受控 4xx）。"""

    def __init__(self, message, status_code=413):
        super().__init__(message)
        self.status_code = status_code


class _DocxReadBudget:
    """2026-12-18：主文档与内嵌 docx 分片共享的解压读取与 HTML 渲染预算。"""

    def __init__(self):
        self.max_part_bytes = constants._DOCX_MAX_PART_BYTES
        self.max_total_bytes = constants._DOCX_MAX_TOTAL_BYTES
        self.used = 0
        self.max_html_depth = constants._DOCX_MAX_HTML_DEPTH
        self.max_html_nodes = constants._DOCX_MAX_HTML_NODES
        self.max_html_work = constants._DOCX_MAX_HTML_WORK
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
