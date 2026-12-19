# -*- coding: utf-8 -*-
"""2026-12-19：表格行、单元格与 AlternateContent 分支的文本行渲染。"""


def _docx_emit_cell_items(items, cell_lines_list, resolve_chunk, refs):
    """2026-12-18：渲染一行里的单元格；AlternateContent 按渲染结果选分支并复用输出。"""
    from docx.oxml.ns import qn

    from .blocks import _docx_block_lines, _docx_trim_blank_edges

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

    from .blocks import _docx_unwrap_items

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
