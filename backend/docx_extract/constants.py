# -*- coding: utf-8 -*-
"""2026-12-19：docx 提取共用的命名空间、分片类型与资源上限。"""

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
