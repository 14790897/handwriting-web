# -*- coding: utf-8 -*-
"""2026-12-19：把 HTML altChunk 的行渲染成文本行（支持表格与嵌套表格对齐）。"""

from .html_tree import (
    block_tags,
    ignored_tags,
    inline_text,
    parse_html,
    table_cells,
    table_part_tags,
    table_rows,
)
from .limits import _DocxReadBudget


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
