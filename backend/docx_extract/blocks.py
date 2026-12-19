# -*- coding: utf-8 -*-
"""2026-12-19：Word 正文段落、文本框、内容控件与表格的块级提取。"""

from .altchunk import _docx_altchunk_lines
from .constants import _MC_ALTERNATE_CONTENT, _MC_CHOICE, _MC_FALLBACK, _MATH_TEXT
from .tables import _docx_emit_row_items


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
