import asyncio
import io
import json
import os
import shutil
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

import app
from app import convert_docx_to_text, read_docx
from docx_extract import _DocxReadBudget, _html_chunk_lines
from docx_extract import altchunk as docx_altchunk
from docx_extract import constants as docx_constants
from docx_extract import package as docx_package


_DRAWING_NS = (
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:v="urn:schemas-microsoft-com:vml"'
)


def _append_body_xml(doc, xml):
    """把一段原始 XML 插到 sectPr 之前（文档末尾）。"""
    body = doc.element.body
    element = parse_xml(xml)
    sect_pr = body.find(qn("w:sectPr"))
    if sect_pr is not None:
        sect_pr.addprevious(element)
    else:
        body.append(element)


def _drawing_textbox(content_xml):
    return (
        "<w:p %s %s><w:r><w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
        "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
        "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
        "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
        "<w:txbxContent>%s</w:txbxContent>"
        "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>"
        "</w:drawing></w:r></w:p>" % (nsdecls("w"), _DRAWING_NS, content_xml)
    )


def _vml_textbox(content_xml):
    return (
        "<w:p %s %s><w:r><w:pict><v:shape style='width:100pt;height:50pt'>"
        "<v:textbox><w:txbxContent>%s</w:txbxContent></v:textbox>"
        "</v:shape></w:pict></w:r></w:p>" % (nsdecls("w"), _DRAWING_NS, content_xml)
    )


def _alternate_content_textbox(content_xml):
    return (
        "<w:p %s %s><w:r><mc:AlternateContent>"
        "<mc:Choice Requires='wps'>"
        "<w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
        "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
        "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
        "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
        "<w:txbxContent>%s</w:txbxContent>"
        "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing>"
        "</mc:Choice>"
        "<mc:Fallback>"
        "<w:pict><v:shape style='width:100pt;height:50pt'>"
        "<v:textbox><w:txbxContent>%s</w:txbxContent></v:textbox>"
        "</v:shape></w:pict>"
        "</mc:Fallback>"
        "</mc:AlternateContent></w:r></w:p>"
        % (nsdecls("w"), _DRAWING_NS, content_xml, content_xml)
    )


def _table_xml(cells):
    rows = []
    for row in cells:
        tcs = "".join(
            "<w:tc><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:tc>" % cell
            for cell in row
        )
        rows.append("<w:tr>%s</w:tr>" % tcs)
    return "<w:tbl>%s</w:tbl>" % "".join(rows)


def _make_strict_docx(src, dst):
    """把普通 docx 的命名空间整体换成 Strict OOXML（含关系文件）。"""
    replacements = (
        (
            b"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
            b"http://purl.oclc.org/ooxml/wordprocessingml/main",
        ),
        (
            b"http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            b"http://purl.oclc.org/ooxml/officeDocument/relationships",
        ),
        (
            b"http://schemas.openxmlformats.org/officeDocument/2006/math",
            b"http://purl.oclc.org/ooxml/officeDocument/math",
        ),
    )
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.endswith(".xml") or item.filename.endswith(".rels"):
                for old, new in replacements:
                    data = data.replace(old, new)
            zout.writestr(item, data)


def _read_zip_entries(path):
    with zipfile.ZipFile(path) as zin:
        return {name: zin.read(name) for name in zin.namelist()}


def _write_zip_entries(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in entries.items():
            zout.writestr(name, data)


def _add_zip_part(
    src,
    dst,
    part_name,
    content,
    content_type,
    rel_id=None,
    rel_type=None,
    rels_path="word/_rels/document.xml.rels",
    target=None,
):
    """往 docx 包里加部件：登记 Content_Types，并可选写入任意 rels 文件的关系。"""
    if target is None:
        target = part_name[len("word/"):] if part_name.startswith("word/") else part_name
    relationship = None
    if rel_id and rel_type:
        relationship = '<Relationship Id="%s" Type="%s" Target="%s"/>' % (
            rel_id,
            rel_type,
            target,
        )
    override = (
        '<Override PartName="/%s" ContentType="%s"/></Types>'
        % (part_name, content_type)
    ).encode("utf-8")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        has_rels = False
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == rels_path and relationship:
                has_rels = True
                data = data.replace(
                    b"</Relationships>",
                    (relationship + "</Relationships>").encode("utf-8"),
                )
            elif item.filename == "[Content_Types].xml":
                data = data.replace(b"</Types>", override)
            zout.writestr(item, data)
        if relationship and not has_rels:
            zout.writestr(
                rels_path,
                (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    "%s</Relationships>" % relationship
                ).encode("utf-8"),
            )
        zout.writestr(part_name, content)


_AFCHUNK_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/aFChunk"
)
_FOOTNOTES_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"
)
_ENDNOTES_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/endnotes"
)
_FOOTNOTES_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
)
_ENDNOTES_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml"
)
_DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
_DOCX_MAIN_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)


def _footnotes_xml(body_xml):
    return ("<w:footnotes %s>%s</w:footnotes>" % (nsdecls("w"), body_xml)).encode(
        "utf-8"
    )


class DocxExtractTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)

    def _path(self, name):
        return str(Path(self.tmpdir) / name)

    def test_table_text_kept_in_document_order(self):
        doc = Document()
        doc.add_paragraph("表格前正文")
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "姓名"
        table.cell(0, 1).text = "年龄"
        table.cell(1, 0).text = "张三"
        table.cell(1, 1).text = "三十"
        doc.add_paragraph("表格后正文")
        doc.save(self._path("table.docx"))

        self.assertEqual(
            read_docx(self._path("table.docx")),
            "表格前正文\n姓名 年龄\n张三 三十\n表格后正文",
        )

    def test_merged_cells_are_not_duplicated(self):
        doc = Document()
        doc.add_paragraph("开头")
        table = doc.add_table(rows=3, cols=3)
        table.cell(0, 0).text = "合并表头"
        table.cell(0, 0).merge(table.cell(0, 2))
        table.cell(1, 0).text = "竖合并"
        table.cell(1, 0).merge(table.cell(2, 0))
        table.cell(1, 1).text = "B1"
        table.cell(1, 2).text = "C1"
        table.cell(2, 1).text = "B2"
        table.cell(2, 2).text = "C2"
        inner = table.cell(2, 2).add_table(rows=2, cols=1)
        inner.cell(0, 0).text = "嵌套甲"
        inner.cell(1, 0).text = "嵌套乙"
        doc.add_paragraph("结尾")
        doc.save(self._path("merge.docx"))

        self.assertEqual(
            read_docx(self._path("merge.docx")),
            "开头\n合并表头\n竖合并 B1 C1\nB2 C2\n嵌套甲\n嵌套乙\n结尾",
        )

    def test_inline_content_control_and_field_text_kept(self):
        doc = Document()
        paragraph = doc.add_paragraph("前")
        paragraph._p.append(
            parse_xml(
                '<w:sdt %s><w:sdtPr/><w:sdtContent><w:r><w:t>控件</w:t></w:r>'
                "</w:sdtContent></w:sdt>" % nsdecls("w")
            )
        )
        paragraph._p.append(parse_xml("<w:r %s><w:t>后</w:t></w:r>" % nsdecls("w")))
        # 删除的修订不该出现在结果里：它的文字在 w:delText 而不是 w:t
        paragraph._p.append(
            parse_xml("<w:del %s><w:r><w:delText>删掉的</w:delText></w:r></w:del>" % nsdecls("w"))
        )
        field = doc.add_paragraph("页码 ")
        field._p.append(
            parse_xml(
                '<w:fldSimple %s w:instr=" PAGE "><w:r><w:t>3</w:t></w:r></w:fldSimple>'
                % nsdecls("w")
            )
        )
        doc.save(self._path("sdt.docx"))

        self.assertEqual(read_docx(self._path("sdt.docx")), "前控件后\n页码 3")

    def test_block_content_control_contents_are_read(self):
        doc = Document()
        doc.add_paragraph("控件外")
        body = doc.element.body
        # 块级内容控件把段落和表格整个包在 w:sdtContent 里
        body.insert(
            len(body) - 1,
            parse_xml(
                "<w:sdt %s><w:sdtPr/><w:sdtContent>"
                "<w:p><w:r><w:t>控件里的正文</w:t></w:r></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>控件里的表格</w:t></w:r></w:p>"
                "</w:tc></w:tr></w:tbl>"
                "</w:sdtContent></w:sdt>" % nsdecls("w")
            ),
        )
        doc.save(self._path("block_sdt.docx"))

        self.assertEqual(
            read_docx(self._path("block_sdt.docx")),
            "控件外\n控件里的正文\n控件里的表格",
        )

    def test_line_break_in_cell_is_aligned_with_neighbour_cells(self):
        doc = Document()
        table = doc.add_table(rows=1, cols=2)
        paragraph = table.cell(0, 0).paragraphs[0]
        paragraph.add_run("A")
        paragraph.add_run().add_break()
        paragraph.add_run("B")
        table.cell(0, 1).text = "X"
        doc.save(self._path("cell_break.docx"))

        # 同一个单元格里的换行也要参与按行对齐，不能把 "A\nB" 整块当成一行
        self.assertEqual(read_docx(self._path("cell_break.docx")), "A X\nB")

    def test_internal_blank_line_in_cell_keeps_alignment(self):
        doc = Document()
        table = doc.add_table(rows=1, cols=2)
        paragraph = table.cell(0, 0).paragraphs[0]
        paragraph.add_run("A")
        paragraph.add_run().add_break()
        paragraph.add_run().add_break()
        paragraph.add_run("B")
        table.cell(0, 1).text = "X\nY\nZ"
        doc.save(self._path("cell_blank_line.docx"))

        # 连续换行留下的空行是列对齐的占位，丢了 B 就会错配到 Y 那一行
        self.assertEqual(
            read_docx(self._path("cell_blank_line.docx")),
            "A X\nY\nB Z",
        )

    def test_content_controls_around_rows_and_cells_are_read(self):
        doc = Document()
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "普通甲"
        table.cell(0, 1).text = "普通乙"
        table.cell(1, 0).text = "控件甲"
        table.cell(1, 1).text = "控件乙"

        tbl = table._tbl
        # 第二行整行包进内容控件（w:sdtRow）
        row = tbl.tr_lst[-1]
        tbl.remove(row)
        row_wrapper = parse_xml("<w:sdt %s><w:sdtPr/><w:sdtContent/></w:sdt>" % nsdecls("w"))
        row_wrapper.find(qn("w:sdtContent")).append(row)
        tbl.append(row_wrapper)

        # 第一行第二格单独包进内容控件（w:sdtCell）
        first_row = tbl.tr_lst[0]
        cell = first_row.tc_lst[-1]
        first_row.remove(cell)
        cell_wrapper = parse_xml("<w:sdt %s><w:sdtPr/><w:sdtContent/></w:sdt>" % nsdecls("w"))
        cell_wrapper.find(qn("w:sdtContent")).append(cell)
        first_row.append(cell_wrapper)
        doc.save(self._path("row_cell_sdt.docx"))

        self.assertEqual(
            read_docx(self._path("row_cell_sdt.docx")),
            "普通甲 普通乙\n控件甲 控件乙",
        )

    def test_hyperlink_text_is_not_dropped(self):
        doc = Document()
        paragraph = doc.add_paragraph("点击 ")
        paragraph._p.append(
            parse_xml(
                '<w:hyperlink %s r:id="rId999"><w:r><w:t>这个链接</w:t></w:r></w:hyperlink>'
                % nsdecls("w", "r")
            )
        )
        doc.save(self._path("link.docx"))

        self.assertEqual(read_docx(self._path("link.docx")), "点击 这个链接")

    def test_document_with_table_skips_pandoc(self):
        # pandoc 的 plain 输出会把表格画成一行行横线，这些横线会被当成分页标记
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "单元格"
        doc.save(self._path("table_only.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("带表格时不应调用 pandoc")
        ) as convert:
            self.assertEqual(convert_docx_to_text(self._path("table_only.docx")), "单元格")
        convert.assert_not_called()

    def test_document_without_table_still_uses_pandoc(self):
        doc = Document()
        doc.add_paragraph("正文")
        doc.save(self._path("plain.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(convert_docx_to_text(self._path("plain.docx")), "pandoc 结果")
        convert.assert_called_once()

    def test_table_inside_text_box_is_read(self):
        # 2026-12-18：PDF 转 Word「保持版式」时表格经常整个落在文本框（w:txbxContent）里
        doc = Document()
        doc.add_paragraph("正文前")
        _append_body_xml(
            doc,
            _drawing_textbox(_table_xml([["姓名", "年龄"], ["张三", "三十"]])),
        )
        doc.add_paragraph("正文后")
        doc.save(self._path("textbox_table.docx"))

        self.assertEqual(
            read_docx(self._path("textbox_table.docx")),
            "正文前\n姓名 年龄\n张三 三十\n正文后",
        )

    def test_vml_textbox_content_is_read(self):
        doc = Document()
        _append_body_xml(
            doc,
            _vml_textbox(
                "<w:p><w:r><w:t>文本框段落</w:t></w:r></w:p>" + _table_xml([["左", "右"]])
            ),
        )
        doc.save(self._path("vml_textbox.docx"))

        self.assertEqual(read_docx(self._path("vml_textbox.docx")), "文本框段落\n左 右")

    def test_alternate_content_textbox_is_read_once(self):
        # 2026-12-18：Word 会在 mc:AlternateContent 的 Choice 与 Fallback 里各存一份文本框
        doc = Document()
        _append_body_xml(
            doc,
            _alternate_content_textbox(_table_xml([["甲", "乙"]])),
        )
        doc.save(self._path("alternate_content_textbox.docx"))

        self.assertEqual(read_docx(self._path("alternate_content_textbox.docx")), "甲 乙")

    def test_paragraph_text_and_textbox_content_are_both_kept(self):
        doc = Document()
        xml = _drawing_textbox("<w:p><w:r><w:t>框内</w:t></w:r></w:p>")
        xml = xml.replace(
            "<w:r><w:drawing>",
            "<w:r><w:t>框外</w:t></w:r><w:r><w:drawing>",
        )
        _append_body_xml(doc, xml)
        doc.save(self._path("textbox_with_paragraph_text.docx"))

        self.assertEqual(
            read_docx(self._path("textbox_with_paragraph_text.docx")),
            "框外\n框内",
        )

    def test_textbox_inside_table_cell_is_read(self):
        doc = Document()
        table = doc.add_table(rows=1, cols=1)
        cell = table.cell(0, 0)
        cell.paragraphs[0].text = "单元格正文"
        cell._tc.append(
            parse_xml(_drawing_textbox("<w:p><w:r><w:t>框内文字</w:t></w:r></w:p>"))
        )
        doc.save(self._path("textbox_in_cell.docx"))

        self.assertEqual(
            read_docx(self._path("textbox_in_cell.docx")),
            "单元格正文\n框内文字",
        )

    def test_custom_xml_wrapped_paragraph_and_table_are_read(self):
        doc = Document()
        _append_body_xml(
            doc,
            "<w:customXml %s w:element='root'>"
            "<w:p><w:r><w:t>前</w:t></w:r>"
            "<w:customXml w:element='inline'><w:r><w:t>内联</w:t></w:r></w:customXml></w:p>"
            "<w:tbl><w:customXml w:element='row'><w:tr>"
            "<w:customXml w:element='cell'><w:tc>"
            "<w:p><w:r><w:t>格一</w:t></w:r></w:p>"
            "</w:tc></w:customXml>"
            "</w:tr></w:customXml></w:tbl>"
            "</w:customXml>" % nsdecls("w"),
        )
        doc.save(self._path("custom_xml.docx"))

        self.assertEqual(read_docx(self._path("custom_xml.docx")), "前内联\n格一")

    def test_block_insertion_and_inline_move_are_kept(self):
        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(
            doc,
            "<w:ins %s w:id='1' w:author='a'><w:p><w:r><w:t>整段插入</w:t></w:r></w:p></w:ins>"
            % nsdecls("w"),
        )
        paragraph = doc.add_paragraph("前")
        paragraph._p.append(
            parse_xml(
                "<w:moveTo %s w:id='2' w:author='a'>"
                "<w:r><w:t>移动来的</w:t></w:r></w:moveTo>" % nsdecls("w")
            )
        )
        doc.save(self._path("tracked.docx"))

        self.assertEqual(
            read_docx(self._path("tracked.docx")),
            "正文\n整段插入\n前移动来的",
        )

    def test_document_with_textbox_skips_pandoc(self):
        doc = Document()
        _append_body_xml(
            doc,
            _drawing_textbox("<w:p><w:r><w:t>文本框里的字</w:t></w:r></w:p>"),
        )
        doc.save(self._path("textbox_only.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("文本框内容不应调用 pandoc")
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("textbox_only.docx")),
                "文本框里的字",
            )
        convert.assert_not_called()

    def test_document_with_custom_xml_skips_pandoc(self):
        doc = Document()
        _append_body_xml(
            doc,
            "<w:customXml %s w:element='x'><w:p><w:r><w:t>customXml 正文</w:t></w:r></w:p>"
            "</w:customXml>" % nsdecls("w"),
        )
        doc.save(self._path("custom_xml_only.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("customXml 不应调用 pandoc")
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("custom_xml_only.docx")),
                "customXml 正文",
            )
        convert.assert_not_called()

    def test_document_with_simple_field_skips_pandoc(self):
        doc = Document()
        paragraph = doc.add_paragraph("页码 ")
        paragraph._p.append(
            parse_xml(
                '<w:fldSimple %s w:instr=" PAGE "><w:r><w:t>3</w:t></w:r></w:fldSimple>'
                % nsdecls("w")
            )
        )
        doc.save(self._path("field_only.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("简单域不应调用 pandoc")
        ) as convert:
            self.assertEqual(convert_docx_to_text(self._path("field_only.docx")), "页码 3")
        convert.assert_not_called()

    def test_empty_textbox_still_uses_pandoc(self):
        doc = Document()
        _append_body_xml(doc, _drawing_textbox("<w:p><w:r><w:t> </w:t></w:r></w:p>"))
        doc.save(self._path("empty_textbox.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("empty_textbox.docx")), "pandoc 结果"
            )
        convert.assert_called_once()

    def test_python_docx_structure_detection_failure_falls_back_to_pandoc(self):
        # 2026-12-18：比如结构探测遇到损坏 / 非标准文档失败时，pandoc 还能读
        doc = Document()
        doc.add_paragraph("正文")
        doc.save(self._path("strict_like.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app, "_docx_needs_own_extractor", side_effect=AttributeError("no body")
        ), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("strict_like.docx")), "pandoc 结果"
            )
        convert.assert_called_once()

    def test_strict_ooxml_table_is_read_without_pandoc(self):
        doc = Document()
        doc.add_paragraph("表格前正文")
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "姓名"
        table.cell(0, 1).text = "年龄"
        table.cell(1, 0).text = "张三"
        table.cell(1, 1).text = "三十"
        doc.add_paragraph("表格后正文")
        doc.save(self._path("normal.docx"))
        _make_strict_docx(self._path("normal.docx"), self._path("strict.docx"))

        self.assertEqual(
            read_docx(self._path("strict.docx")),
            "表格前正文\n姓名 年龄\n张三 三十\n表格后正文",
        )
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("Strict OOXML 表格不应调用 pandoc")
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("strict.docx")),
                "表格前正文\n姓名 年龄\n张三 三十\n表格后正文",
            )
        convert.assert_not_called()

    def test_block_and_row_alternate_content_are_read_once(self):
        mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        doc = Document()
        _append_body_xml(
            doc,
            "<mc:AlternateContent %s %s>"
            "<mc:Choice Requires='wps'><w:p><w:r><w:t>块级 Choice</w:t></w:r></w:p></mc:Choice>"
            "<mc:Fallback><w:p><w:r><w:t>块级 Fallback</w:t></w:r></w:p></mc:Fallback>"
            "</mc:AlternateContent>" % (nsdecls("w"), mc),
        )
        _append_body_xml(
            doc,
            "<w:tbl %s %s><mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc><w:p><w:r><w:t>行 Choice</w:t></w:r></w:p>"
            "</w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>行 Fallback</w:t></w:r></w:p>"
            "</w:tc></w:tr></mc:Fallback>"
            "</mc:AlternateContent></w:tbl>" % (nsdecls("w"), mc),
        )
        doc.save(self._path("block_alternate_content.docx"))

        self.assertEqual(
            read_docx(self._path("block_alternate_content.docx")),
            "块级 Choice\n行 Choice",
        )
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("块级 AlternateContent 不应调用 pandoc"),
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("block_alternate_content.docx")),
                "块级 Choice\n行 Choice",
            )
        convert.assert_not_called()

    def test_empty_choice_textbox_falls_back_to_fallback(self):
        content = _table_xml([["回退文字", ""]])
        doc = Document()
        # 2026-12-18：Choice 只留一个空段落（嵌套文本框不符合 Word 语义）
        xml = _alternate_content_textbox(content).replace(content, "<w:p/>", 1)
        _append_body_xml(doc, xml)
        doc.save(self._path("empty_choice_textbox.docx"))

        self.assertEqual(read_docx(self._path("empty_choice_textbox.docx")), "回退文字")

    def test_paragraph_alternate_content_uses_non_blank_fallback(self):
        doc = Document()
        _append_body_xml(
            doc,
            "<w:p %s xmlns:mc='http://schemas.openxmlformats.org/markup-compatibility/2006'>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:r><w:t xml:space='preserve'> </w:t></w:r></mc:Choice>"
            "<mc:Fallback><w:r><w:t>回退字</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent></w:p>" % nsdecls("w"),
        )
        doc.save(self._path("paragraph_alternate_content.docx"))

        self.assertEqual(
            read_docx(self._path("paragraph_alternate_content.docx")), "回退字"
        )

    def test_block_insertion_skips_pandoc_but_inline_insertion_does_not(self):
        doc = Document()
        _append_body_xml(
            doc,
            "<w:ins %s w:id='1' w:author='a'><w:p><w:r><w:t>整段插入</w:t></w:r></w:p></w:ins>"
            % nsdecls("w"),
        )
        doc.save(self._path("block_insertion.docx"))
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("块级 w:ins 不应调用 pandoc")
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("block_insertion.docx")), "整段插入"
            )
        convert.assert_not_called()

        doc = Document()
        paragraph = doc.add_paragraph("前")
        paragraph._p.append(
            parse_xml(
                "<w:ins %s w:id='2' w:author='a'><w:r><w:t>行内插入</w:t></w:r></w:ins>"
                % nsdecls("w")
            )
        )
        doc.save(self._path("inline_insertion.docx"))
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("inline_insertion.docx")), "pandoc 结果"
            )
        convert.assert_called_once()

    def test_deleted_textbox_does_not_bypass_pandoc(self):
        doc = Document()
        base_xml = _drawing_textbox("<w:p><w:r><w:t>被删文本框</w:t></w:r></w:p>")
        for wrapper in ("del", "moveFrom"):
            marker = "<w:%s w:id='3' w:author='a'><w:r><w:drawing>" % wrapper
            xml = base_xml.replace("<w:r><w:drawing>", marker).replace(
                "</w:drawing></w:r></w:p>",
                "</w:drawing></w:r></w:%s></w:p>" % wrapper,
            )
            _append_body_xml(doc, xml)
        doc.add_paragraph("正文")
        doc.save(self._path("deleted_textbox.docx"))

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("deleted_textbox.docx")), "pandoc 结果"
            )
        convert.assert_called_once()

    def test_desktop_without_pandoc_uses_own_extractor(self):
        doc = Document()
        _append_body_xml(doc, _drawing_textbox("<w:p><w:r><w:t>文本框</w:t></w:r></w:p>"))
        doc.save(self._path("textbox_desktop.docx"))

        with patch.object(app, "_pandoc_available", False), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("无 pandoc 时不应调用 pandoc")
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("textbox_desktop.docx")), "文本框"
            )
        convert.assert_not_called()

    def test_math_text_and_non_breaking_hyphen_are_kept(self):
        doc = Document()
        paragraph = doc.add_paragraph("值 ")
        paragraph._p.append(
            parse_xml(
                "<m:oMath xmlns:m='http://schemas.openxmlformats.org/officeDocument/2006/math'>"
                "<m:r><m:t>x+y</m:t></m:r></m:oMath>"
            )
        )
        paragraph._p.append(
            parse_xml(
                "<w:r %s><w:t> </w:t><w:noBreakHyphen/><w:t>1</w:t></w:r>" % nsdecls("w")
            )
        )
        doc.save(self._path("math.docx"))

        self.assertEqual(read_docx(self._path("math.docx")), "值 x+y -1")

    def test_html_altchunk_paragraph_and_table_are_read(self):
        # 2026-12-18：有些系统把正文和表格放在 w:altChunk 引用的 HTML 分片里
        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        doc.save(self._path("altchunk_base.docx"))
        html = (
            "<html><body><p>分片段落</p>"
            "<table><tr><th>甲</th><th>乙</th></tr>"
            "<tr><td>一</td><td>二</td></tr></table>"
            "<script>var hidden = '隐藏';</script><p>结尾</p></body></html>"
        ).encode("utf-8")
        _add_zip_part(
            self._path("altchunk_base.docx"),
            self._path("altchunk_html.docx"),
            "word/chunk.html",
            html,
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        expected = "正文\n分片段落\n甲 乙\n一 二\n结尾"
        self.assertEqual(read_docx(self._path("altchunk_html.docx")), expected)
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("altChunk 不应调用 pandoc")
        ) as convert:
            self.assertEqual(convert_docx_to_text(self._path("altchunk_html.docx")), expected)
        convert.assert_not_called()
        _make_strict_docx(
            self._path("altchunk_html.docx"), self._path("altchunk_html_strict.docx")
        )
        self.assertEqual(read_docx(self._path("altchunk_html_strict.docx")), expected)

    def test_embedded_docx_altchunk_is_read(self):
        embedded = Document()
        embedded.add_paragraph("内嵌段落")
        table = embedded.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "内嵌甲"
        table.cell(0, 1).text = "内嵌乙"
        embedded_path = self._path("embedded.docx")
        embedded.save(embedded_path)

        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        doc.save(self._path("altchunk_docx_base.docx"))
        with open(embedded_path, "rb") as handle:
            blob = handle.read()
        for name, content_type in (
            ("altchunk_docx.docx", _DOCX_CONTENT_TYPE),
            ("altchunk_docx_main.docx", _DOCX_MAIN_CONTENT_TYPE),
        ):
            _add_zip_part(
                self._path("altchunk_docx_base.docx"),
                self._path(name),
                "word/embedded.docx",
                blob,
                content_type,
                "rIdAlt",
                _AFCHUNK_REL_TYPE,
            )
            self.assertEqual(
                read_docx(self._path(name)),
                "正文\n内嵌段落\n内嵌甲 内嵌乙",
            )
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("内嵌 docx altChunk 不应调用 pandoc"),
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("altchunk_docx_main.docx")),
                "正文\n内嵌段落\n内嵌甲 内嵌乙",
            )
        convert.assert_not_called()

    def test_footnote_and_endnote_text_are_appended(self):
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "单元格"
        paragraph = doc.add_paragraph("正文")
        paragraph._p.append(
            parse_xml(
                "<w:r %s><w:footnoteReference w:id='2'/><w:endnoteReference w:id='1'/></w:r>"
                % nsdecls("w")
            )
        )
        # 2026-12-18：同一个脚注引用两次也只应输出一遍
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        doc.save(self._path("notes_base.docx"))
        footnotes = (
            "<w:footnotes %s>"
            "<w:footnote w:type='separator' w:id='-1'><w:p><w:r><w:t>分隔符</w:t></w:r>"
            "</w:p></w:footnote>"
            "<w:footnote w:type='normal' w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>脚注第二段</w:t></w:r></w:p></w:footnote>"
            "</w:footnotes>" % nsdecls("w")
        ).encode("utf-8")
        endnotes = (
            "<w:endnotes %s><w:endnote w:id='1'><w:p><w:r><w:t>尾注内容</w:t></w:r></w:p>"
            "</w:endnote></w:endnotes>" % nsdecls("w")
        ).encode("utf-8")
        _add_zip_part(
            self._path("notes_base.docx"),
            self._path("notes_step1.docx"),
            "word/footnotes.xml",
            footnotes,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        _add_zip_part(
            self._path("notes_step1.docx"),
            self._path("notes.docx"),
            "word/endnotes.xml",
            endnotes,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
            "rIdEndnotes",
            _ENDNOTES_REL_TYPE,
        )

        expected = "单元格\n正文\n[1] 脚注内容\n脚注第二段\n[1] 尾注内容"
        self.assertEqual(read_docx(self._path("notes.docx")), expected)
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("脚注文档不应调用 pandoc")
        ) as convert:
            self.assertEqual(convert_docx_to_text(self._path("notes.docx")), expected)
        convert.assert_not_called()

    def test_blank_choice_row_and_cell_fall_back_to_fallback(self):
        mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        doc = Document()
        xml = (
            "<w:tbl %s %s>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc><w:p/></w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>回退行</w:t></w:r></w:p></w:tc></w:tr>"
            "</mc:Fallback>"
            "</mc:AlternateContent>"
            "<w:tr>"
            "<w:tc><w:p><w:r><w:t>外格</w:t></w:r></w:p></w:tc>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tc><w:p/></w:tc></mc:Choice>"
            "<mc:Fallback><w:tc><w:p><w:r><w:t>回退格</w:t></w:r></w:p></w:tc></mc:Fallback>"
            "</mc:AlternateContent>"
            "</w:tr></w:tbl>"
        ) % (nsdecls("w"), mc)
        _append_body_xml(doc, xml)
        doc.save(self._path("blank_choice_row.docx"))

        self.assertEqual(
            read_docx(self._path("blank_choice_row.docx")),
            "回退行\n外格 回退格",
        )

    def test_empty_nested_table_choice_falls_back_to_fallback(self):
        mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        empty_table = (
            "<w:tbl><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>"
        )
        selected_table = (
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>嵌套选中</w:t></w:r></w:p>"
            "</w:tc></w:tr></w:tbl>"
        )
        cell_selected_table = (
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>格嵌套选中</w:t></w:r></w:p>"
            "</w:tc></w:tr></w:tbl>"
        )
        doc = Document()
        xml = (
            "<w:tbl %s %s>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc>%s</w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>行回退</w:t></w:r></w:p></w:tc></w:tr></mc:Fallback>"
            "</mc:AlternateContent>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc>%s</w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>不该输出</w:t></w:r></w:p></w:tc></w:tr></mc:Fallback>"
            "</mc:AlternateContent>"
            "<w:tr>"
            "<w:tc><w:p><w:r><w:t>外格</w:t></w:r></w:p></w:tc>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tc>%s</w:tc></mc:Choice>"
            "<mc:Fallback><w:tc><w:p><w:r><w:t>格回退</w:t></w:r></w:p></w:tc></mc:Fallback>"
            "</mc:AlternateContent>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tc>%s</w:tc></mc:Choice>"
            "<mc:Fallback><w:tc><w:p><w:r><w:t>不该输出</w:t></w:r></w:p></w:tc></mc:Fallback>"
            "</mc:AlternateContent>"
            "</w:tr></w:tbl>"
        ) % (
            nsdecls("w"),
            mc,
            empty_table,
            selected_table,
            empty_table,
            cell_selected_table,
        )
        _append_body_xml(doc, xml)
        path = self._path("empty_nested_table_choice.docx")
        doc.save(path)

        self.assertEqual(
            read_docx(path),
            "行回退\n嵌套选中\n外格 格回退 格嵌套选中",
        )

    def test_paragraph_alternate_content_does_not_duplicate_textbox_and_fallback(self):
        doc = Document()
        xml = (
            "<w:p %s %s><mc:AlternateContent>"
            "<mc:Choice Requires='wps'>"
            "<w:r><w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
            "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
            "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
            "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
            "<w:txbxContent><w:p><w:r><w:t>唯一内容</w:t></w:r></w:p></w:txbxContent>"
            "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>"
            "</w:drawing></w:r>"
            "</mc:Choice>"
            "<mc:Fallback><w:r><w:t>唯一内容</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent></w:p>" % (nsdecls("w"), _DRAWING_NS)
        )
        _append_body_xml(doc, xml)
        doc.save(self._path("ac_textbox_fallback_dup.docx"))

        self.assertEqual(
            read_docx(self._path("ac_textbox_fallback_dup.docx")), "唯一内容"
        )

    def test_strict_ooxml_math_text_is_read(self):
        doc = Document()
        table = doc.add_table(rows=1, cols=1)
        paragraph = table.cell(0, 0).paragraphs[0]
        paragraph.add_run("值 ")
        paragraph._p.append(
            parse_xml(
                "<m:oMath xmlns:m='http://schemas.openxmlformats.org/officeDocument/2006/math'>"
                "<m:r><m:t>x+y</m:t></m:r></m:oMath>"
            )
        )
        doc.save(self._path("strict_math_normal.docx"))
        _make_strict_docx(
            self._path("strict_math_normal.docx"),
            self._path("strict_math.docx"),
        )

        self.assertEqual(read_docx(self._path("strict_math.docx")), "值 x+y")
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("Strict 公式表格不应调用 pandoc"),
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("strict_math.docx")), "值 x+y"
            )
        convert.assert_not_called()

    def test_altchunk_content_type_override_is_used(self):
        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        doc.save(self._path("chunk_override_base.docx"))
        html = "<html><body><p>分片</p></body></html>".encode("utf-8")
        _add_zip_part(
            self._path("chunk_override_base.docx"),
            self._path("chunk_override.docx"),
            "word/import.dat",
            html,
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        self.assertEqual(read_docx(self._path("chunk_override.docx")), "正文\n分片")
        _make_strict_docx(
            self._path("chunk_override.docx"),
            self._path("chunk_override_strict.docx"),
        )
        self.assertEqual(
            read_docx(self._path("chunk_override_strict.docx")), "正文\n分片"
        )

    def test_utf16_bom_text_chunk_is_decoded(self):
        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        doc.save(self._path("bom_base.docx"))
        _add_zip_part(
            self._path("bom_base.docx"),
            self._path("bom_text.docx"),
            "word/chunk.txt",
            "AB".encode("utf-16"),
            "text/plain",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        self.assertEqual(read_docx(self._path("bom_text.docx")), "正文\nAB")

    def test_nested_html_table_keeps_outer_cell_text(self):
        html = (
            "<table><tr><td>A<table><tr><td>B</td></tr></table>C</td>"
            "<td>D</td></tr></table>"
        ).encode("utf-8")

        self.assertEqual(_html_chunk_lines(html), ["A D", "B", "C"])

    def test_html_table_with_omitted_closing_tags_is_flushed(self):
        self.assertEqual(
            _html_chunk_lines(b"<table><tr><td>A<td>B</table>"), ["A B"]
        )
        self.assertEqual(
            _html_chunk_lines(b"<table><tr><td>A<tr><td>B</table>"),
            ["A", "B"],
        )

    def test_alternate_content_note_references_follow_selected_branch(self):
        mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        _append_body_xml(
            doc,
            "<mc:AlternateContent %s %s>"
            "<mc:Choice Requires='wps'><w:p><w:r><w:t>选中正文</w:t></w:r></w:p></mc:Choice>"
            "<mc:Fallback><w:p><w:r><w:t>回退正文</w:t>"
            "<w:footnoteReference w:id='2'/></w:r></w:p></mc:Fallback>"
            "</mc:AlternateContent>" % (nsdecls("w"), mc),
        )
        _append_body_xml(
            doc,
            "<mc:AlternateContent %s %s>"
            "<mc:Choice Requires='wps'><w:p/></mc:Choice>"
            "<mc:Fallback><w:p><w:r><w:t>回退带注</w:t>"
            "<w:footnoteReference w:id='3'/></w:r></w:p></mc:Fallback>"
            "</mc:AlternateContent>" % (nsdecls("w"), mc),
        )
        doc.save(self._path("notes_branch_base.docx"))
        _add_zip_part(
            self._path("notes_branch_base.docx"),
            self._path("notes_branch.docx"),
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>不该输出</w:t></w:r></w:p></w:footnote>"
                "<w:footnote w:id='3'><w:p><w:r><w:t>回退脚注</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )

        self.assertEqual(
            read_docx(self._path("notes_branch.docx")),
            "表格\n选中正文\n回退带注\n[1] 回退脚注",
        )

    def test_embedded_docx_altchunk_includes_its_notes(self):
        inner_base = self._path("inner_base.docx")
        inner = Document()
        inner.add_table(rows=1, cols=1).cell(0, 0).text = "内层表格"
        paragraph = inner.add_paragraph("内层正文")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        inner.save(inner_base)
        inner_docx = self._path("inner.docx")
        _add_zip_part(
            inner_base,
            inner_docx,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>内层脚注</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )

        host_base = self._path("host_base.docx")
        host = Document()
        host.add_table(rows=1, cols=1).cell(0, 0).text = "外层表格"
        paragraph = host.add_paragraph("外层正文")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        _append_body_xml(host, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        host.save(host_base)
        host_step = self._path("host_step.docx")
        _add_zip_part(
            host_base,
            host_step,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>外层脚注</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        host_docx = self._path("host.docx")
        _add_zip_part(
            host_step,
            host_docx,
            "word/embedded.docx",
            Path(inner_docx).read_bytes(),
            _DOCX_CONTENT_TYPE,
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        self.assertEqual(
            read_docx(host_docx),
            "外层表格\n外层正文\n内层表格\n内层正文\n[1] 内层脚注\n[1] 外层脚注",
        )

    def test_note_altchunk_uses_note_part_relationships(self):
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        paragraph = doc.add_paragraph("正文")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        doc.save(self._path("note_chunk_base.docx"))
        footnotes = (
            "<w:footnotes %s %s>"
            "<w:footnote w:id='2'><w:p><w:r><w:t>脚注前</w:t></w:r></w:p>"
            "<w:altChunk r:id='rIdNoteChunk'/></w:footnote>"
            "</w:footnotes>" % (nsdecls("w"), nsdecls("r"))
        ).encode("utf-8")
        step = self._path("note_chunk_step.docx")
        _add_zip_part(
            self._path("note_chunk_base.docx"),
            step,
            "word/footnotes.xml",
            footnotes,
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        _add_zip_part(
            step,
            self._path("note_chunk.docx"),
            "word/note_chunk.html",
            "<html><body><p>脚注分片</p></body></html>".encode("utf-8"),
            "text/html",
            "rIdNoteChunk",
            _AFCHUNK_REL_TYPE,
            rels_path="word/_rels/footnotes.xml.rels",
            target="note_chunk.html",
        )

        self.assertEqual(
            read_docx(self._path("note_chunk.docx")),
            "表格\n正文\n[1] 脚注前\n脚注分片",
        )

    def test_main_document_and_notes_are_resolved_from_package_relationships(self):
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        paragraph = doc.add_paragraph("正文")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        doc.save(self._path("rel_base.docx"))
        step = self._path("rel_step.docx")
        _add_zip_part(
            self._path("rel_base.docx"),
            step,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        step2 = self._path("rel_step2.docx")
        _add_zip_part(
            step,
            step2,
            "word/chunk.html",
            "<html><body><p>分片</p></body></html>".encode("utf-8"),
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )
        entries = _read_zip_entries(step2)
        renames = {
            "word/document.xml": "parts/main.xml",
            "word/_rels/document.xml.rels": "parts/_rels/main.xml.rels",
            "word/footnotes.xml": "parts/notes/refs.xml",
            "word/chunk.html": "parts/chunk.html",
        }
        moved = {renames.get(name, name): data for name, data in entries.items()}
        moved["_rels/.rels"] = moved["_rels/.rels"].replace(
            b"word/document.xml", b"parts/main.xml"
        )
        moved["parts/_rels/main.xml.rels"] = moved[
            "parts/_rels/main.xml.rels"
        ].replace(b'Target="footnotes.xml"', b'Target="notes/refs.xml"')
        content_types = moved["[Content_Types].xml"]
        for old, new in (
            (b"/word/document.xml", b"/parts/main.xml"),
            (b"/word/footnotes.xml", b"/parts/notes/refs.xml"),
            (b"/word/chunk.html", b"/parts/chunk.html"),
        ):
            content_types = content_types.replace(old, new)
        moved["[Content_Types].xml"] = content_types
        custom = self._path("custom_main_part.docx")
        _write_zip_entries(custom, moved)

        self.assertEqual(
            read_docx(custom),
            "表格\n正文\n分片\n[1] 脚注内容",
        )

    def test_altchunk_in_selected_fallback_skips_pandoc(self):
        mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        doc = Document()
        _append_body_xml(
            doc,
            "<mc:AlternateContent %s %s>"
            "<mc:Choice Requires='wps'><w:p/></mc:Choice>"
            "<mc:Fallback><w:altChunk r:id='rIdAlt'/></mc:Fallback>"
            "</mc:AlternateContent>" % (nsdecls("w", "r"), mc),
        )
        doc.save(self._path("fallback_chunk_base.docx"))
        _add_zip_part(
            self._path("fallback_chunk_base.docx"),
            self._path("fallback_chunk.docx"),
            "word/chunk.html",
            "<html><body><p>回退分片</p></body></html>".encode("utf-8"),
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("Fallback 里的 altChunk 不应调用 pandoc"),
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(self._path("fallback_chunk.docx")), "回退分片"
            )
        convert.assert_not_called()

    def test_raw_document_xml_does_not_resolve_external_entities(self):
        secret = Path(self.tmpdir) / "secret.txt"
        secret.write_text("TOP_SECRET_VALUE", encoding="utf-8")
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        doc.add_paragraph("正文")
        base = self._path("xxe_base.docx")
        doc.save(base)
        entries = _read_zip_entries(base)
        doctype = (
            '<!DOCTYPE w:document [<!ENTITY xxe SYSTEM "%s">]>' % secret.as_uri()
        ).encode("utf-8")
        document_xml = entries["word/document.xml"].replace(
            b"?>", b"?>" + doctype, 1
        )
        document_xml = document_xml.replace(
            "<w:t>正文</w:t>".encode("utf-8"),
            "<w:t>正文&xxe;</w:t>".encode("utf-8"),
        )
        entries["word/document.xml"] = document_xml
        xxe_path = self._path("xxe.docx")
        _write_zip_entries(xxe_path, entries)

        result = read_docx(xxe_path)
        self.assertNotIn("TOP_SECRET_VALUE", result)
        self.assertIn("正文", result)
        self.assertIn("表格", result)

    def test_notes_xml_does_not_resolve_external_entities(self):
        secret = Path(self.tmpdir) / "secret_notes.txt"
        secret.write_text("TOP_SECRET_VALUE", encoding="utf-8")
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        paragraph = doc.add_paragraph("正文")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        base = self._path("xxe_notes_base.docx")
        doc.save(base)
        footnotes = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<!DOCTYPE w:footnotes [<!ENTITY xxe SYSTEM "%s">]>'
            "<w:footnotes %s><w:footnote w:id='2'>"
            "<w:p><w:r><w:t>脚注&xxe;</w:t></w:r></w:p></w:footnote></w:footnotes>"
            % (secret.as_uri(), nsdecls("w"))
        ).encode("utf-8")
        xxe_path = self._path("xxe_notes.docx")
        _add_zip_part(
            base,
            xxe_path,
            "word/footnotes.xml",
            footnotes,
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )

        result = read_docx(xxe_path)
        self.assertNotIn("TOP_SECRET_VALUE", result)
        self.assertIn("脚注", result)
        self.assertIn("表格", result)

    def test_strict_plain_docx_falls_back_when_pandoc_fails(self):
        doc = Document()
        doc.add_paragraph("正文")
        doc.save(self._path("strict_plain_normal.docx"))
        _make_strict_docx(
            self._path("strict_plain_normal.docx"),
            self._path("strict_plain.docx"),
        )

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=RuntimeError("pandoc 不支持 Strict"),
        ) as convert:
            self.assertEqual(convert_docx_to_text(self._path("strict_plain.docx")), "正文")
        convert.assert_called_once()


    def test_alternate_content_note_ref_only_branch_is_selected(self):
        mc = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        _append_body_xml(
            doc,
            "<w:p %s %s><mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:r><w:footnoteReference w:id='2'/></w:r></mc:Choice>"
            "<mc:Fallback><w:r><w:t>段落回退</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent></w:p>" % (nsdecls("w"), mc),
        )
        _append_body_xml(
            doc,
            "<mc:AlternateContent %s %s>"
            "<mc:Choice Requires='wps'><w:p><w:r><w:footnoteReference w:id='3'/></w:r></w:p></mc:Choice>"
            "<mc:Fallback><w:p><w:r><w:t>块回退</w:t></w:r></w:p></mc:Fallback>"
            "</mc:AlternateContent>" % (nsdecls("w"), mc),
        )
        base = self._path("note_ref_only_base.docx")
        doc.save(base)
        out = self._path("note_ref_only.docx")
        _add_zip_part(
            base,
            out,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>段落注</w:t></w:r></w:p></w:footnote>"
                "<w:footnote w:id='3'><w:p><w:r><w:t>块级注</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )

        self.assertEqual(
            read_docx(out), "表格\n\n\n[1] 段落注\n[2] 块级注"
        )

    def test_math_only_textbox_is_visible_in_alternate_content(self):
        doc = Document()
        math_box = (
            "<w:p><m:oMath xmlns:m='http://schemas.openxmlformats.org/officeDocument/2006/math'>"
            "<m:r><m:t>E=mc</m:t></m:r></m:oMath></w:p>"
        )
        fallback = "<w:p><w:r><w:t>回退</w:t></w:r></w:p>"
        xml = _alternate_content_textbox(math_box)
        index = xml.rfind(math_box)
        xml = xml[:index] + fallback + xml[index + len(math_box):]
        _append_body_xml(doc, xml)
        path = self._path("math_textbox_fallback.docx")
        doc.save(path)

        self.assertEqual(read_docx(path), "E=mc")

    def test_opc_part_names_are_case_insensitive(self):
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
        paragraph = doc.add_paragraph("正文")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        base = self._path("case_base.docx")
        doc.save(base)
        step = self._path("case_step.docx")
        _add_zip_part(
            base,
            step,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        step2 = self._path("case_step2.docx")
        _add_zip_part(
            step,
            step2,
            "word/chunk.html",
            "<html><body><p>分片</p></body></html>".encode("utf-8"),
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )
        entries = _read_zip_entries(step2)
        renames = {
            "[Content_Types].xml": "[content_types].XML",
            "_rels/.rels": "_RELS/.RELS",
            "word/document.xml": "WORD/Document.XML",
            "word/footnotes.xml": "WORD/FootNotes.XML",
            "word/chunk.html": "WORD/Chunk.HTML",
        }
        moved = {renames.get(name, name): data for name, data in entries.items()}
        out = self._path("case_parts.docx")
        _write_zip_entries(out, moved)

        expected = "表格\n正文\n分片\n[1] 脚注内容"
        self.assertEqual(read_docx(out), expected)
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("大小写不一致的部件不应调用 pandoc"),
        ) as convert:
            self.assertEqual(convert_docx_to_text(out), expected)
        convert.assert_not_called()

    def test_html_table_caption_is_kept_before_rows(self):
        html = (
            "<table><caption>表标题</caption>"
            "<tr><th>甲</th><th>乙</th></tr>"
            "<tr><td>一</td><td>二</td></tr></table>"
        ).encode("utf-8")

        self.assertEqual(
            _html_chunk_lines(html), ["表标题", "甲 乙", "一 二"]
        )

    def test_altchunk_content_type_charset_parameter_is_used(self):
        cases = (
            (
                "html",
                "word/chunk.html",
                "text/html; charset=utf-16-le",
                "<html><body><p>分片</p></body></html>".encode("utf-16-le"),
                "正文\n分片",
            ),
            (
                "text",
                "word/chunk.txt",
                "text/plain; charset=utf-16-le",
                "分片文本".encode("utf-16-le"),
                "正文\n分片文本",
            ),
        )
        for name, part_name, content_type, payload, expected in cases:
            doc = Document()
            doc.add_paragraph("正文")
            _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
            base = self._path("charset_%s_base.docx" % name)
            doc.save(base)
            out = self._path("charset_%s.docx" % name)
            _add_zip_part(
                base,
                out,
                part_name,
                payload,
                content_type,
                "rIdAlt",
                _AFCHUNK_REL_TYPE,
            )
            self.assertEqual(read_docx(out), expected)

    def test_deeply_nested_html_does_not_raise_recursion_error(self):
        spans = (
            "<div>" + "<span>" * 200 + "深层文字" + "</span>" * 200 + "</div>"
        ).encode("utf-8")
        self.assertEqual(_html_chunk_lines(spans), ["深层文字"])

        depth = 100
        nested_table = (
            "<table><tr><td>" * depth + "深层表格" + "</td></tr></table>" * depth
        ).encode("utf-8")
        self.assertEqual(_html_chunk_lines(nested_table), ["深层表格"])

    def test_html_nesting_depth_limit_is_enforced(self):
        with self.assertRaises(app._DocxLimitError) as ctx:
            _html_chunk_lines(
                ("<span>" * 2000 + "x" + "</span>" * 2000).encode("utf-8")
            )
        self.assertEqual(ctx.exception.status_code, 400)
        with self.assertRaises(app._DocxLimitError):
            _html_chunk_lines(
                (
                    "<table><tr><td>" * 200 + "x" + "</td></tr></table>" * 200
                ).encode("utf-8")
            )

    def test_html_render_work_and_node_budgets_are_enforced(self):
        html = (
            "<table><tr><td>X</td><td>" + "Y" * 1000 + "</td></tr></table>"
        ).encode("utf-8")
        with patch.object(docx_constants, "_DOCX_MAX_HTML_WORK", 1500):
            with self.assertRaises(app._DocxLimitError):
                _html_chunk_lines(html)
        with patch.object(docx_constants, "_DOCX_MAX_HTML_NODES", 10):
            with self.assertRaises(app._DocxLimitError):
                _html_chunk_lines(b"<p>" + b"<span>x</span>" * 10 + b"</p>")

        with patch.object(docx_constants, "_DOCX_MAX_HTML_WORK", 5000):
            budget = _DocxReadBudget()
            _html_chunk_lines(b"<p>" + b"x" * 100 + b"</p>", budget=budget)
            self.assertGreater(budget.html_work, 0)
            with self.assertRaises(app._DocxLimitError):
                _html_chunk_lines(
                    b"<p>" + b"x" * 5000 + b"</p>", budget=budget
                )

    def test_docx_part_size_limit_is_enforced_without_pandoc_fallback(self):
        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        base = self._path("part_limit_base.docx")
        doc.save(base)
        bomb = (
            "<html><body><p>" + "A" * 200000 + "</p></body></html>"
        ).encode("utf-8")
        out = self._path("part_limit.docx")
        _add_zip_part(
            base,
            out,
            "word/chunk.html",
            bomb,
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        with patch.object(docx_constants, "_DOCX_MAX_PART_BYTES", 100000), patch.object(
            app, "_pandoc_available", True
        ), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("体积超限不应回退 pandoc"),
        ) as convert:
            with self.assertRaises(app._DocxLimitError) as ctx:
                convert_docx_to_text(out)
        self.assertEqual(ctx.exception.status_code, 413)
        convert.assert_not_called()

    def test_docx_total_expanded_size_limit_is_enforced(self):
        doc = Document()
        doc.add_paragraph("正文")
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt1'/>" % nsdecls("w", "r"))
        _append_body_xml(doc, "<w:altChunk %s r:id='rIdAlt2'/>" % nsdecls("w", "r"))
        base = self._path("total_limit_base.docx")
        doc.save(base)
        step = self._path("total_limit_step.docx")
        _add_zip_part(
            base,
            step,
            "word/chunk1.html",
            ("<p>" + "A" * 100000 + "</p>").encode("utf-8"),
            "text/html",
            "rIdAlt1",
            _AFCHUNK_REL_TYPE,
        )
        out = self._path("total_limit.docx")
        _add_zip_part(
            step,
            out,
            "word/chunk2.html",
            ("<p>" + "B" * 100000 + "</p>").encode("utf-8"),
            "text/html",
            "rIdAlt2",
            _AFCHUNK_REL_TYPE,
        )

        with patch.object(docx_constants, "_DOCX_MAX_TOTAL_BYTES", 180000):
            with self.assertRaises(app._DocxLimitError) as ctx:
                read_docx(out)
        self.assertEqual(ctx.exception.status_code, 413)

    def test_embedded_docx_shares_total_read_budget(self):
        inner = Document()
        inner.add_paragraph("内层")
        inner_path = self._path("budget_inner.docx")
        inner.save(inner_path)
        host = Document()
        host.add_paragraph("外层")
        _append_body_xml(host, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        host_base = self._path("budget_host_base.docx")
        host.save(host_base)
        host_path = self._path("budget_host.docx")
        _add_zip_part(
            host_base,
            host_path,
            "word/embedded.docx",
            Path(inner_path).read_bytes(),
            _DOCX_CONTENT_TYPE,
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )
        self.assertEqual(read_docx(host_path), "外层\n内层")

        with zipfile.ZipFile(host_path) as zf:
            sizes = {info.filename: info.file_size for info in zf.infolist()}
        host_total = sum(
            sizes[name]
            for name in (
                "[Content_Types].xml",
                "_rels/.rels",
                "word/document.xml",
                "word/_rels/document.xml.rels",
                "word/embedded.docx",
            )
        )
        with patch.object(docx_constants, "_DOCX_MAX_TOTAL_BYTES", host_total + 10):
            with self.assertRaises(app._DocxLimitError) as ctx:
                read_docx(host_path)
        self.assertEqual(ctx.exception.status_code, 413)

    def test_embedded_docx_nesting_depth_is_limited(self):
        inner = Document()
        inner.add_paragraph("内层")
        inner_path = self._path("depth_inner.docx")
        inner.save(inner_path)

        middle = Document()
        middle.add_paragraph("中层")
        _append_body_xml(middle, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        middle_base = self._path("depth_middle_base.docx")
        middle.save(middle_base)
        middle_path = self._path("depth_middle.docx")
        _add_zip_part(
            middle_base,
            middle_path,
            "word/inner.docx",
            Path(inner_path).read_bytes(),
            _DOCX_CONTENT_TYPE,
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        host = Document()
        host.add_paragraph("外层")
        _append_body_xml(host, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        host_base = self._path("depth_host_base.docx")
        host.save(host_base)
        host_path = self._path("depth_host.docx")
        _add_zip_part(
            host_base,
            host_path,
            "word/middle.docx",
            Path(middle_path).read_bytes(),
            _DOCX_CONTENT_TYPE,
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        self.assertEqual(read_docx(host_path), "外层\n中层\n内层")
        with patch.object(docx_constants, "_DOCX_MAX_NESTING_DEPTH", 1), patch.object(
            app, "_pandoc_available", True
        ), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("嵌套超限不应回退 pandoc"),
        ) as convert:
            with self.assertRaises(app._DocxLimitError) as ctx:
                convert_docx_to_text(host_path)
        self.assertEqual(ctx.exception.status_code, 400)
        convert.assert_not_called()

    def test_corrupt_embedded_docx_chunk_is_still_skipped(self):
        host = Document()
        host.add_paragraph("外层")
        _append_body_xml(host, "<w:altChunk %s r:id='rIdAlt'/>" % nsdecls("w", "r"))
        host_base = self._path("corrupt_chunk_base.docx")
        host.save(host_base)
        host_path = self._path("corrupt_chunk.docx")
        _add_zip_part(
            host_base,
            host_path,
            "word/broken.docx",
            b"not a zip file",
            _DOCX_CONTENT_TYPE,
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        self.assertEqual(read_docx(host_path), "外层")

    def test_paragraph_choice_textbox_altchunk_uses_rendered_output(self):
        xml = (
            "<w:p %s %s xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>"
            "<mc:AlternateContent><mc:Choice Requires='wps'>"
            "<w:r><w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
            "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
            "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
            "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
            "<w:txbxContent><w:altChunk r:id='rIdAlt'/></w:txbxContent>"
            "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>"
            "</w:drawing></w:r></mc:Choice>"
            "<mc:Fallback><w:r><w:t>Preview</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent></w:p>" % (nsdecls("w"), _DRAWING_NS)
        )
        cases = (
            (
                "textbox_chunk_text",
                b"<html><body><p>\xe6\xa1\x86\xe5\x86\x85\xe5\x88\x86\xe7\x89\x87</p></body></html>",
                "框内分片",
            ),
            (
                "textbox_chunk_blank",
                b"<html><body><p>   </p></body></html>",
                "Preview",
            ),
        )
        for name, html, expected in cases:
            doc = Document()
            _append_body_xml(doc, xml)
            base = self._path(name + "_base.docx")
            doc.save(base)
            out = self._path(name + ".docx")
            _add_zip_part(
                base,
                out,
                "word/chunk.html",
                html,
                "text/html",
                "rIdAlt",
                _AFCHUNK_REL_TYPE,
            )
            with patch.object(
                docx_altchunk, "_html_chunk_lines", wraps=_html_chunk_lines
            ) as render_html:
                self.assertEqual(read_docx(out), expected)
            self.assertEqual(render_html.call_count, 1)

    def test_row_and_cell_choice_altchunk_uses_rendered_output(self):
        doc = Document()
        xml = (
            "<w:tbl %s xmlns:mc='http://schemas.openxmlformats.org/markup-compatibility/2006' "
            "xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc><w:altChunk r:id='rIdBlank'/></w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>行回退</w:t></w:r></w:p></w:tc></w:tr></mc:Fallback>"
            "</mc:AlternateContent>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc><w:altChunk r:id='rIdText'/></w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>不该输出</w:t></w:r></w:p></w:tc></w:tr></mc:Fallback>"
            "</mc:AlternateContent>"
            "<w:tr>"
            "<w:tc><w:p><w:r><w:t>外格</w:t></w:r></w:p></w:tc>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tc><w:altChunk r:id='rIdBlank'/></w:tc></mc:Choice>"
            "<mc:Fallback><w:tc><w:p><w:r><w:t>格回退</w:t></w:r></w:p></w:tc></mc:Fallback>"
            "</mc:AlternateContent>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tc><w:altChunk r:id='rIdText'/></w:tc></mc:Choice>"
            "<mc:Fallback><w:tc><w:p><w:r><w:t>不该输出</w:t></w:r></w:p></w:tc></mc:Fallback>"
            "</mc:AlternateContent>"
            "</w:tr></w:tbl>" % nsdecls("w")
        )
        _append_body_xml(doc, xml)
        base = self._path("row_cell_chunk_base.docx")
        doc.save(base)
        blank_html = b"<html><body>   <p> </p></body></html>"
        text_html = (
            b"<html><body><p>"
            + "分片文字".encode("utf-8")
            + b"</p></body></html>"
        )
        step = self._path("row_cell_chunk_step.docx")
        _add_zip_part(
            base,
            step,
            "word/blank.html",
            blank_html,
            "text/html",
            "rIdBlank",
            _AFCHUNK_REL_TYPE,
        )
        out = self._path("row_cell_chunk.docx")
        _add_zip_part(
            step,
            out,
            "word/text.html",
            text_html,
            "text/html",
            "rIdText",
            _AFCHUNK_REL_TYPE,
        )

        with patch.object(
            docx_altchunk, "_html_chunk_lines", wraps=_html_chunk_lines
        ) as render_html:
            self.assertEqual(
                read_docx(out),
                "行回退\n分片文字\n外格 格回退 分片文字",
            )
        rendered = [call.args[0] for call in render_html.call_args_list]
        self.assertEqual(
            sum(1 for data in rendered if b"\xe5\x88\x86\xe7\x89\x87\xe6\x96\x87\xe5\xad\x97" in data),
            2,
        )
        self.assertEqual(
            sum(1 for data in rendered if b"<p> </p>" in data),
            2,
        )

    def test_altchunk_limit_error_propagates_from_branch_selection(self):
        doc = Document()
        _append_body_xml(
            doc,
            "<w:tbl %s xmlns:mc='http://schemas.openxmlformats.org/markup-compatibility/2006' "
            "xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>"
            "<mc:AlternateContent>"
            "<mc:Choice Requires='wps'><w:tr><w:tc><w:altChunk r:id='rIdAlt'/></w:tc></w:tr></mc:Choice>"
            "<mc:Fallback><w:tr><w:tc><w:p><w:r><w:t>预览</w:t></w:r></w:p></w:tc></w:tr></mc:Fallback>"
            "</mc:AlternateContent></w:tbl>" % nsdecls("w"),
        )
        base = self._path("chunk_limit_base.docx")
        doc.save(base)
        out = self._path("chunk_limit.docx")
        _add_zip_part(
            base,
            out,
            "word/chunk.html",
            b"<html><body><p>x</p></body></html>",
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        with patch.object(
            docx_altchunk,
            "_html_chunk_lines",
            side_effect=app._DocxLimitError("DOCX content is too large to process"),
        ):
            with self.assertRaises(app._DocxLimitError):
                read_docx(out)

    def test_notes_with_altchunk_route_to_own_extractor(self):
        doc = Document()
        doc.add_paragraph("正文")
        paragraph = doc.add_paragraph("带注")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        base = self._path("note_routing_base.docx")
        doc.save(base)
        step = self._path("note_routing_step.docx")
        _add_zip_part(
            base,
            step,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>脚注前</w:t></w:r></w:p>"
                "<w:altChunk xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships' "
                "r:id='rIdNoteChunk'/></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        out = self._path("note_routing.docx")
        _add_zip_part(
            step,
            out,
            "word/note_chunk.html",
            b"<html><body><p>\xe8\x84\x9a\xe6\xb3\xa8\xe5\x88\x86\xe7\x89\x87</p></body></html>",
            "text/html",
            "rIdNoteChunk",
            _AFCHUNK_REL_TYPE,
            rels_path="word/_rels/footnotes.xml.rels",
            target="note_chunk.html",
        )

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc,
            "convert_file",
            side_effect=AssertionError("注文 altChunk 不应调用 pandoc"),
        ) as convert:
            self.assertEqual(
                convert_docx_to_text(out),
                "正文\n带注\n[1] 脚注前\n脚注分片",
            )
        convert.assert_not_called()

    def test_plain_notes_stay_on_pandoc_path(self):
        doc = Document()
        doc.add_paragraph("正文")
        paragraph = doc.add_paragraph("带注")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        base = self._path("plain_note_base.docx")
        doc.save(base)
        out = self._path("plain_note.docx")
        _add_zip_part(
            base,
            out,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )

        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(convert_docx_to_text(out), "pandoc 结果")
        convert.assert_called_once()

    def test_failed_part_read_is_charged_to_budget(self):
        doc = Document()
        doc.add_paragraph("正文")
        base = self._path("bad_crc_base.docx")
        doc.save(base)
        step = self._path("bad_crc_step.docx")
        footnotes = _footnotes_xml(
            "<w:footnote w:id='2'><w:p><w:r><w:t>CRC_BAD_MARKER</w:t></w:r></w:p></w:footnote>"
        )
        _add_zip_part(
            base,
            step,
            "word/footnotes.xml",
            footnotes,
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        entries = _read_zip_entries(step)
        stored = self._path("bad_crc.docx")
        with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as zout:
            for name, data in entries.items():
                zout.writestr(name, data)
        raw = Path(stored).read_bytes()
        marker = b"CRC_BAD_MARKER"
        index = raw.find(marker)
        self.assertNotEqual(index, -1)
        Path(stored).write_bytes(raw[:index] + b"X" + raw[index + 1:])

        with docx_package._DocxPackage(stored) as package:
            package._read_rels(package.main_part)
            before = package.budget.used
            notes = package.load_notes()
            charged = package.budget.used - before
        self.assertEqual(notes, {"footnote": {}, "endnote": {}})
        self.assertGreaterEqual(charged, len(entries["word/footnotes.xml"]))

    def test_corrupt_altchunk_falls_back_and_charges_budget(self):
        xml = (
            "<w:p %s %s xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>"
            "<mc:AlternateContent><mc:Choice Requires='wps'>"
            "<w:r><w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
            "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
            "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
            "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
            "<w:txbxContent><w:altChunk r:id='rIdAlt'/></w:txbxContent>"
            "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>"
            "</w:drawing></w:r></mc:Choice>"
            "<mc:Fallback><w:r><w:t>Preview</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent></w:p>" % (nsdecls("w"), _DRAWING_NS)
        )
        doc = Document()
        _append_body_xml(doc, xml)
        base = self._path("corrupt_chunk_base.docx")
        doc.save(base)
        step = self._path("corrupt_chunk_step.docx")
        html = b"<html><body><p>BAD_CRC_CHUNK</p></body></html>"
        _add_zip_part(
            base,
            step,
            "word/chunk.html",
            html,
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )
        stored = self._path("corrupt_chunk.docx")
        with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as zout:
            for name, data in _read_zip_entries(step).items():
                zout.writestr(name, data)
        raw = Path(stored).read_bytes()
        index = raw.find(b"BAD_CRC_CHUNK")
        self.assertNotEqual(index, -1)
        Path(stored).write_bytes(raw[:index] + b"X" + raw[index + 1:])

        with docx_package._DocxPackage(stored) as package:
            package._read_rels(package.main_part)
            before = package.budget.used
            self.assertIsNone(package._resolve_chunk(package.main_part, "rIdAlt"))
            charged = package.budget.used - before
        self.assertGreaterEqual(charged, len(html))
        self.assertEqual(read_docx(stored), "Preview")
        with patch.object(app, "_pandoc_available", True), patch.object(
            app.pypandoc, "convert_file", side_effect=AssertionError("不应调用 pandoc")
        ) as convert:
            self.assertEqual(convert_docx_to_text(stored), "Preview")
        convert.assert_not_called()

    def test_routing_skips_unreferenced_huge_note_part(self):
        doc = Document()
        doc.add_paragraph("正文")
        paragraph = doc.add_paragraph("带注")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        base = self._path("routing_note_limit_base.docx")
        doc.save(base)
        step = self._path("routing_note_limit_step.docx")
        _add_zip_part(
            base,
            step,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        out = self._path("routing_note_limit.docx")
        huge_endnotes = (
            "<w:endnotes %s><w:endnote w:id='2'><w:p><w:r><w:t>%s</w:t></w:r></w:p>"
            "</w:endnote></w:endnotes>" % (nsdecls("w"), "X" * 5000)
        ).encode("utf-8")
        _add_zip_part(
            step,
            out,
            "word/endnotes.xml",
            huge_endnotes,
            _ENDNOTES_CONTENT_TYPE,
            "rIdEndnotes",
            _ENDNOTES_REL_TYPE,
        )

        with patch.object(app, "_pandoc_available", True), patch.object(
            docx_constants, "_DOCX_MAX_PART_BYTES", 4096
        ), patch.object(
            app.pypandoc, "convert_file", return_value="pandoc 结果"
        ) as convert:
            self.assertEqual(convert_docx_to_text(out), "pandoc 结果")
        convert.assert_called_once()

    def test_append_notes_skips_unreferenced_huge_note_part(self):
        doc = Document()
        doc.add_paragraph("前")
        table = doc.add_table(rows=1, cols=1)
        table.cell(0, 0).text = "表"
        paragraph = doc.add_paragraph("带注")
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        base = self._path("append_note_limit_base.docx")
        doc.save(base)
        step = self._path("append_note_limit_step.docx")
        _add_zip_part(
            base,
            step,
            "word/footnotes.xml",
            _footnotes_xml(
                "<w:footnote w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p></w:footnote>"
            ),
            _FOOTNOTES_CONTENT_TYPE,
            "rIdFootnotes",
            _FOOTNOTES_REL_TYPE,
        )
        out = self._path("append_note_limit.docx")
        huge_endnotes = (
            "<w:endnotes %s><w:endnote w:id='2'><w:p><w:r><w:t>%s</w:t></w:r></w:p>"
            "</w:endnote></w:endnotes>" % (nsdecls("w"), "X" * 5000)
        ).encode("utf-8")
        _add_zip_part(
            step,
            out,
            "word/endnotes.xml",
            huge_endnotes,
            _ENDNOTES_CONTENT_TYPE,
            "rIdEndnotes",
            _ENDNOTES_REL_TYPE,
        )

        with patch.object(docx_constants, "_DOCX_MAX_PART_BYTES", 4096):
            self.assertEqual(read_docx(out), "前\n表\n带注\n[1] 脚注内容")

    def test_referenced_huge_note_part_limit_propagates(self):
        doc = Document()
        paragraph = doc.add_paragraph("带注")
        paragraph._p.append(
            parse_xml("<w:r %s><w:endnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        base = self._path("referenced_note_limit_base.docx")
        doc.save(base)
        out = self._path("referenced_note_limit.docx")
        huge_endnotes = (
            "<w:endnotes %s><w:endnote w:id='2'><w:p><w:r><w:t>%s</w:t></w:r></w:p>"
            "</w:endnote></w:endnotes>" % (nsdecls("w"), "X" * 5000)
        ).encode("utf-8")
        _add_zip_part(
            base,
            out,
            "word/endnotes.xml",
            huge_endnotes,
            _ENDNOTES_CONTENT_TYPE,
            "rIdEndnotes",
            _ENDNOTES_REL_TYPE,
        )

        with patch.object(app, "_pandoc_available", True), patch.object(
            docx_constants, "_DOCX_MAX_PART_BYTES", 4096
        ), patch.object(app.pypandoc, "convert_file") as convert:
            with self.assertRaises(app._DocxLimitError):
                convert_docx_to_text(out)
        convert.assert_not_called()

    def test_docx_wide_row_with_multiline_cell_aligns_in_column_order(self):
        cell_count = 1000
        cells = "".join(
            "<w:tc><w:p><w:r><w:t>x</w:t></w:r></w:p></w:tc>"
            for _ in range(cell_count)
        )
        cells += (
            "<w:tc><w:p><w:r><w:t>L1</w:t></w:r></w:p><w:p/>"
            "<w:p><w:r><w:t>L3</w:t></w:r></w:p></w:tc>"
        )
        cells += (
            "<w:tc><w:p><w:r><w:t>R1</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>R2</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>R3</w:t></w:r></w:p></w:tc>"
        )
        doc = Document()
        _append_body_xml(
            doc, "<w:tbl %s><w:tr>%s</w:tr></w:tbl>" % (nsdecls("w"), cells)
        )
        path = self._path("wide_docx_row.docx")
        doc.save(path)

        self.assertEqual(
            read_docx(path).split("\n"),
            [" ".join(["x"] * cell_count + ["L1", "R1"]), "R2", "L3 R3"],
        )

    def test_optional_chunk_oserror_falls_back_and_limit_propagates(self):
        xml = (
            "<w:p %s %s xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>"
            "<mc:AlternateContent><mc:Choice Requires='wps'>"
            "<w:r><w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
            "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
            "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
            "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
            "<w:txbxContent><w:altChunk r:id='rIdAlt'/></w:txbxContent>"
            "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>"
            "</w:drawing></w:r></mc:Choice>"
            "<mc:Fallback><w:r><w:t>Preview</w:t></w:r></mc:Fallback>"
            "</mc:AlternateContent></w:p>" % (nsdecls("w"), _DRAWING_NS)
        )
        doc = Document()
        _append_body_xml(doc, xml)
        base = self._path("bzip2_chunk_base.docx")
        doc.save(base)
        out = self._path("bzip2_chunk.docx")
        _add_zip_part(
            base,
            out,
            "word/chunk.html",
            b"<html><body><p>BZIP2</p></body></html>",
            "text/html",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )
        original_read_part = docx_package._DocxPackage.read_part

        def fail_bzip2(package, part_path):
            if part_path.endswith("chunk.html"):
                raise OSError("Invalid data stream")
            return original_read_part(package, part_path)

        with patch.object(docx_package._DocxPackage, "read_part", fail_bzip2):
            self.assertEqual(read_docx(out), "Preview")

        def fail_limit(package, part_path):
            if part_path.endswith("chunk.html"):
                raise app._DocxLimitError("DOCX content is too large to process")
            return original_read_part(package, part_path)

        with patch.object(docx_package._DocxPackage, "read_part", fail_limit):
            with self.assertRaises(app._DocxLimitError):
                read_docx(out)

    def test_inline_wrapper_br_preserves_paragraph_breaks(self):
        self.assertEqual(
            _html_chunk_lines(b"<p>A<span><br></span>B</p>"), ["A", "B"]
        )
        self.assertEqual(
            _html_chunk_lines(b"<p>A<span><em><br></em></span>B</p>"),
            ["A", "B"],
        )
        self.assertEqual(
            _html_chunk_lines(b"<p>A<span>B<br>C</span>D</p>"), ["AB", "CD"]
        )
        self.assertEqual(
            _html_chunk_lines(b"<p>A<span><em>B<br>C</em>D</span>E</p>"),
            ["AB", "CDE"],
        )
        self.assertEqual(
            _html_chunk_lines(
                b"<table><tr><td>A<span><br></span>B</td></tr></table>"
            ),
            ["A B"],
        )
        self.assertEqual(
            _html_chunk_lines(
                b"<table><tr><td>A<span>B<br>C</span>D</td></tr></table>"
            ),
            ["AB CD"],
        )
        self.assertEqual(
            _html_chunk_lines(b"<div>A<a>X<br><div>Z</div>Y</a>B</div>"),
            ["AX", "Z", "YB"],
        )

    def test_unmatched_end_tags_are_bounded(self):
        start = time.monotonic()
        html = (b"<span>" * 200) + b"ok" + (b"</b>" * 8000)
        self.assertEqual(_html_chunk_lines(html), ["ok"])
        self.assertEqual(_html_chunk_lines(b"<td>" * 200), [])
        self.assertLess(time.monotonic() - start, 2.0)

    def test_html_wide_row_with_multiline_cell_aligns_in_column_order(self):
        cell_count = 1000
        html = (
            "<table><tr>"
            + "<td>x</td>" * cell_count
            + "<td><p>L1</p><p>L2</p><p>L3</p></td></tr></table>"
        ).encode("utf-8")

        self.assertEqual(
            _html_chunk_lines(html),
            [" ".join(["x"] * cell_count + ["L1"]), "L2", "L3"],
        )

    def test_textfileprocess_returns_413_for_limit_error(self):
        from starlette.datastructures import UploadFile
        from starlette.requests import Request

        upload_dir = Path(self.tmpdir) / "textfileprocess"
        upload_dir.mkdir()
        previous_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self.addCleanup(os.chdir, previous_cwd)
        doc = Document()
        doc.add_paragraph("正文")
        path = self._path("endpoint_limit.docx")
        doc.save(path)
        upload = UploadFile(
            filename="limit.docx", file=io.BytesIO(Path(path).read_bytes())
        )
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/textfileprocess",
                "headers": [],
                "client": ("testclient", 12345),
                "server": ("testserver", 80),
                "scheme": "http",
                "query_string": b"",
            }
        )
        with patch.object(app, "_pandoc_available", False), patch.object(
            docx_constants, "_DOCX_MAX_PART_BYTES", 10
        ):
            response = asyncio.run(app.textfileprocess.__wrapped__(request, upload))
        self.assertEqual(response.status_code, 413)
        self.assertIn("too large", json.loads(response.body)["error"])
        self.assertEqual(list(upload_dir.iterdir()), [])

    def test_textfileprocess_shortens_long_upload_filename(self):
        from starlette.datastructures import UploadFile
        from starlette.requests import Request

        upload_dir = Path(self.tmpdir) / "textfileprocess"
        upload_dir.mkdir()
        previous_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self.addCleanup(os.chdir, previous_cwd)
        doc = Document()
        doc.add_paragraph("正文")
        path = self._path("endpoint_long_name.docx")
        doc.save(path)
        upload = UploadFile(
            filename="a" * 219 + ".docx",
            file=io.BytesIO(Path(path).read_bytes()),
        )
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/textfileprocess",
                "headers": [],
                "client": ("testclient", 12345),
                "server": ("testserver", 80),
                "scheme": "http",
                "query_string": b"",
            }
        )
        with patch.object(app, "_pandoc_available", False):
            response = asyncio.run(app.textfileprocess.__wrapped__(request, upload))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.body)["text"], "正文")
        self.assertEqual(list(upload_dir.iterdir()), [])

    def test_textfileprocess_failed_cleanup_uses_unique_path_and_scheduled_sweep(self):
        from starlette.datastructures import UploadFile
        from starlette.requests import Request

        upload_dir = Path(self.tmpdir) / "textfileprocess"
        upload_dir.mkdir()
        (Path(self.tmpdir) / "temp").mkdir()
        previous_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self.addCleanup(os.chdir, previous_cwd)
        doc = Document()
        doc.add_paragraph("正文")
        path = self._path("endpoint_failed_cleanup.docx")
        doc.save(path)
        upload = UploadFile(
            filename="limit.docx", file=io.BytesIO(Path(path).read_bytes())
        )
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/textfileprocess",
                "headers": [],
                "client": ("testclient", 12345),
                "server": ("testserver", 80),
                "scheme": "http",
                "query_string": b"",
            }
        )
        with patch.object(app, "_pandoc_available", False), patch.object(
            docx_constants, "_DOCX_MAX_PART_BYTES", 10
        ), patch.object(app, "safe_remove_file", return_value=False):
            response = asyncio.run(app.textfileprocess.__wrapped__(request, upload))
        self.assertEqual(response.status_code, 413)
        names = {item.name for item in upload_dir.iterdir()}
        self.assertEqual(len(names), 2)
        temp_name = next(name for name in names if name.endswith(".docx"))
        self.assertRegex(temp_name, r"^[0-9a-f]{32}\.docx$")
        self.assertNotEqual(temp_name, "limit.docx")
        self.assertIn(temp_name + ".cleanup", names)
        self.assertEqual((upload_dir / temp_name).stat().st_size, 0)
        active = upload_dir / "active-upload.docx"
        active.write_text("in progress", encoding="utf-8")
        app.schedule_clean.clear_temp_dir()
        self.assertEqual(
            sorted(item.name for item in upload_dir.iterdir()),
            ["active-upload.docx"],
        )

    def test_scheduled_sweep_retries_failed_released_upload(self):
        upload_dir = Path(self.tmpdir) / "textfileprocess"
        upload_dir.mkdir()
        previous_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self.addCleanup(os.chdir, previous_cwd)
        released = upload_dir / "released.docx"
        released.write_text("released", encoding="utf-8")
        app.schedule_clean.defer_upload_cleanup(str(released))
        marker = Path(str(released) + ".cleanup")
        self.assertTrue(marker.exists())

        real_unlink = os.unlink

        def busy_unlink(path):
            if os.path.basename(path) == "released.docx":
                raise PermissionError("file is in use")
            return real_unlink(path)

        with patch.object(app.schedule_clean.os, "unlink", side_effect=busy_unlink):
            app.schedule_clean.clear_temp_dir()
        self.assertTrue(released.exists())
        self.assertTrue(marker.exists())

        app.schedule_clean.clear_temp_dir()
        self.assertFalse(released.exists())
        self.assertFalse(marker.exists())


    def test_clear_temp_dir_guards_listdir_errors(self):
        upload_dir = Path(self.tmpdir) / "textfileprocess"
        upload_dir.mkdir()
        (Path(self.tmpdir) / "temp").mkdir()
        previous_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self.addCleanup(os.chdir, previous_cwd)
        active = upload_dir / "active.docx"
        active.write_text("active", encoding="utf-8")
        released = upload_dir / "released.docx"
        released.write_text("released", encoding="utf-8")
        app.schedule_clean.defer_upload_cleanup(str(released))

        real_listdir = os.listdir

        def deny_temp(path):
            if path == "./temp":
                raise PermissionError("denied")
            return real_listdir(path)

        with patch.object(app.schedule_clean.os, "listdir", side_effect=deny_temp):
            app.schedule_clean.clear_temp_dir()
        self.assertTrue(active.exists())
        self.assertFalse(released.exists())

        def deny_both(path):
            if path in ("./temp", "./textfileprocess"):
                raise PermissionError("denied")
            return real_listdir(path)

        with patch.object(app.schedule_clean.os, "listdir", side_effect=deny_both):
            app.schedule_clean.clear_temp_dir()
        self.assertTrue(active.exists())


if __name__ == "__main__":
    unittest.main()
