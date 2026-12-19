# -*- coding: utf-8 -*-
"""2026-12-19：把 HTML altChunk 解析成宽松 DOM，并提供块级/表格遍历工具。"""

from html.parser import HTMLParser

from .xml_utils import _decode_docx_chunk_text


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
