"""没有背景图、也没填宽高时按文字内容自动裁切页面（issue #115）。

以前这种情况会直接回 400 "Missing required field: background_image"，
现在宽度缺省用默认页宽，高度 = 行数 × 行距 + 上下边距；行数由 handright
自己的排版数出来，超过默认页高就退回整页排版。
"""

import asyncio
import base64
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import app as app_module
from app import GenerateHandwritingParams, generate_handwriting_impl

FONT_PATH = Path(__file__).resolve().parents[1] / "font_assets" / "云烟体.ttf"


def build_params(**overrides):
    values = dict(
        text="第一行\n第二行",
        font_size="40",
        line_spacing="60",
        fill="(0, 0, 0, 255)",
        left_margin="10",
        top_margin="10",
        right_margin="10",
        bottom_margin="10",
        word_spacing="0",
        line_spacing_sigma="0",
        font_size_sigma="0",
        word_spacing_sigma="0",
        perturb_x_sigma="0",
        perturb_y_sigma="0",
        perturb_theta_sigma="0",
        preview="true",
        full_preview="true",
    )
    values.update(overrides)
    return GenerateHandwritingParams(**values)


def render_pages(params):
    """直接跑 generate_handwriting_impl，返回解码后的每页图片。"""
    with patch("app.psutil.cpu_percent", return_value=0):
        response = asyncio.run(
            generate_handwriting_impl(
                "http://localhost/",
                params,
                background_image=None,
                font_file=FONT_PATH.read_bytes(),
            )
        )
    payload = json.loads(response.body)
    assert payload["status"] == "success", payload
    pages = []
    for encoded in payload["images"]:
        image = Image.open(io.BytesIO(base64.b64decode(encoded)))
        image.load()
        pages.append(image)
    return pages


class AutoPageSizeTest(unittest.TestCase):
    def test_auto_page_draws_rule_under_the_last_line(self):
        """自动高度正好填满页面时，最后一条横线也要画出来（单行页不能一条都没有）。"""
        pages = render_pages(build_params(text="单行", isUnderlined="true"))

        self.assertEqual(len(pages), 1)
        image = pages[0]
        self.assertEqual(image.size, (app_module.AUTO_PAGE_DEFAULT_WIDTH, 60 + 10 + 10))
        # 最后一条横线落在 height - bottom_margin 上，右侧远离文字，只可能是横线
        self.assertEqual(image.getpixel((2000, image.height - 10)), (0, 0, 0))

    def test_auto_page_with_zero_bottom_margin_keeps_rule_inside_the_image(self):
        """下边距为 0 时最后一条线会落在 height 上，要夹到最后一行像素（height-1）。"""
        pages = render_pages(
            build_params(
                text="单行",
                isUnderlined="true",
                top_margin="10",
                bottom_margin="0",
            )
        )

        self.assertEqual(len(pages), 1)
        image = pages[0]
        self.assertEqual(image.size, (app_module.AUTO_PAGE_DEFAULT_WIDTH, 60 + 10))
        self.assertEqual(image.getpixel((2000, image.height - 1)), (0, 0, 0))

    def test_invalid_dimension_values_do_not_break_background_image_path(self):
        """背景图路径不关心宽高：客户端传了非法宽高也不能让任务失败。"""
        background = io.BytesIO()
        Image.new("RGB", (200, 200), "white").save(background, format="PNG")

        with patch("app.psutil.cpu_percent", return_value=0):
            response = asyncio.run(
                generate_handwriting_impl(
                    "http://localhost/",
                    build_params(width="12.5", text="背景图"),
                    background_image=background.getvalue(),
                    font_file=FONT_PATH.read_bytes(),
                )
            )

        payload = json.loads(response.body)
        self.assertEqual(payload["status"], "success", payload)
        self.assertEqual(len(payload["images"]), 1)

    def test_missing_dimensions_crop_page_to_text_height(self):
        """宽高都留空：宽度用默认页宽，高度正好放下两行。"""
        pages = render_pages(build_params())

        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].size, (app_module.AUTO_PAGE_DEFAULT_WIDTH, 2 * 60 + 10 + 10))

    def test_line_count_comes_from_handright_layout(self):
        """行数按实际排版算：三行文字高度就是三行，不多留空白。"""
        pages = render_pages(build_params(text="一\n二\n三"))

        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].size, (app_module.AUTO_PAGE_DEFAULT_WIDTH, 3 * 60 + 10 + 10))

    def test_height_missing_uses_given_width_and_crops_to_text(self):
        """只填宽度、不填高度时，高度仍按文字内容算。"""
        pages = render_pages(build_params(width="600", text="自动高度"))

        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].size, (600, 60 + 10 + 10))

    def test_width_missing_uses_default_width_and_given_height(self):
        """只填高度、不填宽度时，宽度补默认页宽。"""
        pages = render_pages(build_params(height="300", text="显式高度"))

        self.assertEqual(len(pages), 1)
        self.assertEqual(
            pages[0].size, (app_module.AUTO_PAGE_DEFAULT_WIDTH, 300)
        )

    def test_explicit_dimensions_keep_working(self):
        """显式宽高是原有路径，不能被自动裁切改写。"""
        pages = render_pages(build_params(width="400", height="300", text="显式尺寸"))

        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].size, (400, 300))

    def test_long_text_falls_back_to_paginated_default_height(self):
        """行数折算的高度超过上限时退回整页排版，由 handright 分页。"""
        # 把上限调小，避免测试真的去渲染 3507px 高的整页
        with patch.object(app_module, "AUTO_PAGE_MAX_HEIGHT", 100):
            pages = render_pages(
                build_params(
                    text="字" * 800,
                    font_size="20",
                    line_spacing="30",
                    left_margin="5",
                    top_margin="5",
                    right_margin="5",
                    bottom_margin="5",
                )
            )

        self.assertGreaterEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(page.size[0], app_module.AUTO_PAGE_DEFAULT_WIDTH)
            self.assertEqual(page.size[1], 100)

    def test_measurement_and_render_share_the_same_seeds(self):
        """渲染必须复用测量时的种子 —— 丢了 seeds 就会多出只含溢出行的一页。

        行为断言抓不住这个回归（行数对种子不敏感的文本上，渲染换一组种子照样是
        一页），所以直接记录两次 handwrite 调用收到的 seed 做比对。
        """
        calls = []
        real_handwrite = app_module.handwrite

        def recording_handwrite(text, template, seed=None, mapper=map, **kwargs):
            calls.append({"seed": seed, "measure": mapper is not map})
            return real_handwrite(text, template, seed=seed, mapper=mapper, **kwargs)

        with patch.object(app_module, "handwrite", side_effect=recording_handwrite):
            render_pages(build_params(text="自动高度"))

        measured = [call["seed"] for call in calls if call["measure"]]
        rendered = [call["seed"] for call in calls if not call["measure"]]
        self.assertTrue(measured)
        self.assertNotIn(None, measured)
        self.assertEqual(measured, rendered)

    def test_measurement_and_render_pick_the_same_strikethrough_chars(self):
        """涂改挑的错字来自全局 RNG：两遍排版必须选中同一串错字，否则行数可能差一行。"""
        phase = {"current": None}
        picks = {"measure": [], "render": []}
        real_handwrite = app_module.handwrite
        real_randint = app_module.random.randint

        def handwrite_wrapper(*args, **kwargs):
            phase["current"] = "measure" if kwargs.get("mapper") is not None else "render"
            return real_handwrite(*args, **kwargs)

        def randint_wrapper(a, b):
            value = real_randint(a, b)
            if phase["current"]:
                picks[phase["current"]].append(value)
            return value

        params = build_params(
            text=("The quick brown fox jumps over the lazy dog " * 12)[:400],
            font_size="40",
            line_spacing="60",
            strikethrough_probability="0.05",
        )
        with patch.object(
            app_module, "handwrite", side_effect=handwrite_wrapper
        ), patch.object(app_module.random, "randint", side_effect=randint_wrapper):
            pages = render_pages(params)

        self.assertEqual(len(pages), 1)
        self.assertTrue(picks["measure"])
        self.assertEqual(picks["measure"], picks["render"])

    def test_empty_text_returns_400(self):
        """空文本以前返回 200 + 空 ZIP，现在要明确报错而不是静默成功。"""
        with patch("app.psutil.cpu_percent", return_value=0):
            response = asyncio.run(
                generate_handwriting_impl(
                    "http://localhost/",
                    build_params(text="   "),
                    background_image=None,
                    font_file=FONT_PATH.read_bytes(),
                )
            )

        self.assertEqual(response.status_code, 400)
        payload = json.loads(response.body)
        self.assertEqual(payload["status"], "fail")

    def test_nonzero_jitter_renders_a_single_page(self):
        """开启随机扰动时仍只生成一页（种子契约由上面的用例直接校验）。"""
        # 文本必须自动换行，才走得到“量行数”的分支
        pages = render_pages(
            build_params(
                text="春眠不觉晓，处处闻啼鸟。夜来风雨声，花落知多少。" * 3,
                font_size="40",
                line_spacing="60",
                font_size_sigma="2",
                word_spacing_sigma="2",
                line_spacing_sigma="1",
            )
        )

        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].width, app_module.AUTO_PAGE_DEFAULT_WIDTH)

    def test_manual_page_break_pages_share_the_auto_height(self):
        """手动分页符仍然生效；多页共用同一个自动高度（取各页所需行数的最大值）。"""
        pages = render_pages(build_params(text="第一页\n第二行\n---\n第三页"))

        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(
                page.size, (app_module.AUTO_PAGE_DEFAULT_WIDTH, 2 * 60 + 10 + 10)
            )


if __name__ == "__main__":
    unittest.main()
