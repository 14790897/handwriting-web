import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

import app
from app import convert_docx_to_text, read_docx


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
    )
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.endswith(".xml") or item.filename.endswith(".rels"):
                for old, new in replacements:
                    data = data.replace(old, new)
            zout.writestr(item, data)


def _add_zip_part(src, dst, part_name, content, content_type, rel_id, rel_type):
    """往 docx 包里加一个部件，并在 document.xml.rels 与 [Content_Types].xml 里登记。"""
    target = part_name[len("word/"):] if part_name.startswith("word/") else part_name
    rel = (
        '<Relationship Id="%s" Type="%s" Target="%s"/></Relationships>'
        % (rel_id, rel_type, target)
    ).encode("utf-8")
    override = (
        '<Override PartName="/%s" ContentType="%s"/></Types>'
        % (part_name, content_type)
    ).encode("utf-8")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/_rels/document.xml.rels":
                data = data.replace(b"</Relationships>", rel)
            elif item.filename == "[Content_Types].xml":
                data = data.replace(b"</Types>", override)
            zout.writestr(item, data)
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
        ):
            self.assertEqual(convert_docx_to_text(self._path("table_only.docx")), "单元格")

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
        # Word 会在 mc:AlternateContent 的 Choice 与 Fallback 里各存一份文本框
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
        ):
            self.assertEqual(
                convert_docx_to_text(self._path("textbox_only.docx")),
                "文本框里的字",
            )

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
        ):
            self.assertEqual(
                convert_docx_to_text(self._path("custom_xml_only.docx")),
                "customXml 正文",
            )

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
        ):
            self.assertEqual(convert_docx_to_text(self._path("field_only.docx")), "页码 3")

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
        # 比如 Strict OOXML：python-docx 0.8.11 认不出它的命名空间，pandoc 还能读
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
        ):
            self.assertEqual(
                convert_docx_to_text(self._path("strict.docx")),
                "表格前正文\n姓名 年龄\n张三 三十\n表格后正文",
            )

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
        ):
            self.assertEqual(
                convert_docx_to_text(self._path("block_alternate_content.docx")),
                "块级 Choice\n行 Choice",
            )

    def test_empty_choice_textbox_falls_back_to_fallback(self):
        content = _table_xml([["回退文字", ""]])
        empty_choice = (
            "<w:p %s %s><w:r><w:drawing><wp:inline><wp:extent cx='1' cy='1'/>"
            "<wp:docPr id='1' name='textbox'/><a:graphic><a:graphicData "
            "uri='http://schemas.microsoft.com/office/word/2010/wordprocessingShape'>"
            "<wps:wsp><wps:cNvSpPr txBox='1'/><wps:spPr/><wps:txbx>"
            "<w:txbxContent><w:p/></w:txbxContent>"
            "</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline>"
            "</w:drawing></w:r></w:p>" % (nsdecls("w"), _DRAWING_NS)
        )
        doc = Document()
        xml = _alternate_content_textbox(content).replace(content, empty_choice, 1)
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
        ):
            self.assertEqual(
                convert_docx_to_text(self._path("block_insertion.docx")), "整段插入"
            )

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
        ):
            self.assertEqual(
                convert_docx_to_text(self._path("textbox_desktop.docx")), "文本框"
            )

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
        ):
            self.assertEqual(convert_docx_to_text(self._path("altchunk_html.docx")), expected)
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
        _add_zip_part(
            self._path("altchunk_docx_base.docx"),
            self._path("altchunk_docx.docx"),
            "word/embedded.docx",
            blob,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "rIdAlt",
            _AFCHUNK_REL_TYPE,
        )

        self.assertEqual(
            read_docx(self._path("altchunk_docx.docx")),
            "正文\n内嵌段落\n内嵌甲 内嵌乙",
        )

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
        # 同一个脚注引用两次也只应输出一遍
        paragraph._p.append(
            parse_xml("<w:r %s><w:footnoteReference w:id='2'/></w:r>" % nsdecls("w"))
        )
        doc.save(self._path("notes_base.docx"))
        footnotes = (
            "<w:footnotes %s>"
            "<w:footnote w:type='separator' w:id='-1'><w:p><w:r><w:t>分隔符</w:t></w:r>"
            "</w:p></w:footnote>"
            "<w:footnote w:id='2'><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p>"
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
        ):
            self.assertEqual(convert_docx_to_text(self._path("notes.docx")), expected)


if __name__ == "__main__":
    unittest.main()
