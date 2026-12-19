# -*- coding: utf-8 -*-
"""2026-12-19：docx 文本提取入口：正文、脚注尾注与是否走自有提取器的判断。"""

import logging

from .blocks import (
    _docx_block_lines,
    _docx_has_supported_content,
    _docx_trim_blank_edges,
)
from .constants import _MC_ALTERNATE_CONTENT, _MC_CHOICE, _MC_FALLBACK
from .package import _DocxPackage

logger = logging.getLogger("app")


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
