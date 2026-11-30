import asyncio
import base64
import itertools
import json
import math
import random
import re
import time
from typing import Any, Optional, Union

import psutil
from dotenv import load_dotenv
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

# run_in_threadpool 已移除：handwrite() 返回惰性生成器（map 对象），
# 真正的 CPU 密集渲染在后续 for 循环消费生成器时才发生，
# 而 generate_handwriting_impl 整体运行在 BackgroundTask 里，HTTP 请求已秒回，
# 所以 run_in_threadpool 在此场景下无法真正释放事件循环。
from handright import Template, handwrite

# from threading import Thread
from PIL import Image, ImageDraw, ImageFont

from linebreak import break_lines

load_dotenv()
import gc
import io
import logging
import mimetypes
import os
import shutil
import tempfile
from uuid import uuid4

from werkzeug.utils import secure_filename

# 2026-10-03：PyPDF2 / python-docx / identify（opencv + sklearn）/ pdf（PyMuPDF）原本都在
# 模块级导入，但它们只服务于少数几个接口，却让每次启动都得先把它们的 DLL 全部载入
# （实测 sklearn 一家就占整个 import app 的七成）。现已下沉到各自的使用处按需导入。
# 注意：下面这几个符号被 backend/tests 打了补丁，别一起挪走 —— handright 的
# Template/handwrite 和 PIL 的 ImageFont 必须保持模块级属性。


# 安全文件删除函数
def safe_remove_directory(directory_path, max_retries=5):
    """安全删除目录，带重试机制和更强的文件处理"""
    if not os.path.exists(directory_path):
        return True

    for attempt in range(max_retries):
        try:
            # 强制垃圾回收，释放可能的文件句柄
            gc.collect()
            # 等待更长时间让系统释放文件句柄
            time.sleep(0.2 * (attempt + 1))  # 递增等待时间

            # 递归删除所有文件和子目录
            deleted_files = []
            failed_files = []

            for root, dirs, files in os.walk(directory_path, topdown=False):
                # 删除文件
                for file in files:
                    file_path = os.path.join(root, file)
                    if safe_remove_single_file(file_path, max_retries=2):
                        deleted_files.append(file_path)
                    else:
                        failed_files.append(file_path)

                # 删除空目录
                for dir in dirs:
                    dir_path = os.path.join(root, dir)
                    try:
                        if os.path.exists(dir_path) and not os.listdir(dir_path):
                            os.rmdir(dir_path)
                    except Exception as dir_e:
                        logger.warning(
                            f"Failed to delete subdirectory {dir_path}: {dir_e}"
                        )

            # 如果有文件删除失败，记录但继续尝试删除目录
            if failed_files:
                logger.warning(
                    f"Failed to delete {len(failed_files)} files: {failed_files[:3]}..."
                )

            # 最后尝试删除根目录
            if os.path.exists(directory_path):
                try:
                    os.rmdir(directory_path)
                    logger.info(
                        f"Successfully deleted temp directory: {directory_path}"
                    )
                    return True
                except OSError as e:
                    if e.errno == 145:  # 目录不为空
                        # 列出剩余文件
                        remaining_files = []
                        try:
                            for root, dirs, files in os.walk(directory_path):
                                remaining_files.extend(
                                    [os.path.join(root, f) for f in files]
                                )
                        except:
                            pass
                        logger.warning(
                            f"Directory not empty, remaining files: {remaining_files[:5]}"
                        )
                    raise

        except Exception as e:
            logger.warning(
                f"Attempt {attempt + 1} to delete {directory_path} failed: {e}"
            )
            if attempt < max_retries - 1:
                time.sleep(1.0 * (attempt + 1))  # 递增等待时间
            else:
                logger.error(
                    f"Failed to delete temp directory after {max_retries} attempts: {directory_path}"
                )
                # 最后尝试：标记目录为稍后清理
                try:
                    cleanup_marker = os.path.join(directory_path, ".cleanup_later")
                    with open(cleanup_marker, "w") as f:
                        f.write(f"Failed to delete at {time.time()}")
                    logger.info(f"Marked directory for later cleanup: {directory_path}")
                except:
                    pass
    return False


def safe_remove_single_file(file_path, max_retries=3):
    """安全删除单个文件"""
    if not os.path.exists(file_path):
        return True

    for attempt in range(max_retries):
        try:
            # 确保文件不是只读
            os.chmod(file_path, 0o777)

            # 强制垃圾回收
            gc.collect()
            time.sleep(0.1)

            # 尝试删除文件
            os.remove(file_path)
            return True

        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(0.3 * (attempt + 1))
            else:
                logger.warning(f"Failed to delete file {file_path}: {e}")
    return False


def safe_remove_file(file_path, max_retries=3):
    """安全删除文件，带重试机制"""
    result = safe_remove_single_file(file_path, max_retries)
    if result:
        logger.info(f"Successfully deleted file: {file_path}")
    else:
        logger.error(f"Failed to delete file after {max_retries} attempts: {file_path}")
    return result


def safe_save_and_close_image(image, image_path):
    """安全保存并关闭图片，确保文件句柄被释放"""
    try:
        # 保存图片
        image.save(image_path)

        # 如果图片对象有 close 方法，调用它
        # if hasattr(image, "close"):
        #     image.close()

        # # 强制垃圾回收
        # gc.collect()

        # # 等待一小段时间确保文件句柄被释放
        # time.sleep(0.1)

        return True
    except Exception as e:
        logger.error(f"Failed to save image {image_path}: {e}")
        return False


def cleanup_marked_directories():
    """清理项目内标记为稍后清理的目录"""
    project_temp_base = "./temp"

    # 确保项目临时目录存在
    os.makedirs(project_temp_base, exist_ok=True)

    try:
        for item in os.listdir(project_temp_base):
            item_path = os.path.join(project_temp_base, item)
            if os.path.isdir(item_path) and item.startswith("tmp"):
                cleanup_marker = os.path.join(item_path, ".cleanup_later")
                if os.path.exists(cleanup_marker):
                    try:
                        # 检查标记时间，如果超过1小时则尝试清理
                        with open(cleanup_marker, "r") as f:
                            content = f.read()
                            if "Failed to delete at" in content:
                                timestamp = float(
                                    content.split("Failed to delete at ")[1]
                                )
                                if time.time() - timestamp > 3600:  # 1小时后
                                    logger.info(
                                        f"Attempting to cleanup marked directory: {item_path}"
                                    )
                                    if safe_remove_directory(item_path, max_retries=2):
                                        logger.info(
                                            f"Successfully cleaned up marked directory: {item_path}"
                                        )
                    except Exception as e:
                        logger.warning(
                            f"Failed to cleanup marked directory {item_path}: {e}"
                        )
    except Exception as e:
        logger.warning(f"Error during cleanup of marked directories: {e}")


# 装饰器 7.15
from functools import wraps

# 定时清理文件 10.28
import schedule_clean

# sentry 错误报告7.7
import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration

# 限制请求速率 7.9
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from task_store import cleanup_expired as cleanup_expired_generation_tasks
from task_store import get_active_task_count as get_generation_active_task_count
from task_store import get_queue_metrics as get_generation_queue_metrics
from task_store import get_task as get_generation_task
from task_store import pop_task as pop_generation_task
from task_store import read_result_file
from task_store import set_task as set_generation_task
from task_types import (
    GenerateHandwritingParams,
    GenerationTask,
    form_dependency_from_model,
)

# 获取环境变量
mysql_host = os.getenv("MYSQL_HOST", "db")
enable_user_auth = os.getenv("ENABLE_USER_AUTH", "false")
# 桌面版（Electron + PyInstaller 打包）标志，由 desktop_main.py 设置
DESKTOP_MODE = os.getenv("DESKTOP_MODE", "false").lower() == "true"


def read_app_version():
    """应用版本号，供前端页面展示。

    优先环境变量：桌面版由 Electron 传 app.getVersion()，拿到的是真正安装的那个版本；
    否则读随包分发的 VERSION（发版时由 scripts/sync-version.js 写入，进后端镜像与
    PyInstaller 的 datas）；都没有就返回空串，前端不显示。
    """
    override = os.getenv("HANDWRITING_APP_VERSION", "").strip()
    if override:
        return override
    version_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
    try:
        with open(version_file, encoding="utf-8") as fp:
            return fp.read().strip()
    except OSError:
        return ""


app_version = read_app_version()
# 获取当前路径
current_path = os.getcwd()
# 创建一个子文件夹用于存储输出的图片
output_path = os.path.join(current_path, "output")
# 如果子文件夹不存在，就创建它
if not os.path.exists(output_path):
    os.makedirs(output_path)
directory = ["./textfileprocess", "imagefileprocess"]
for directory in directory:
    if not os.path.exists(directory):
        os.makedirs(directory)

font_assets_dir = os.getenv("FONT_ASSETS_DIR", "./font_assets")
font_assets_bundled_dir = os.getenv("FONT_ASSETS_BUNDLED_DIR", "./font_assets")

def sync_font_assets(source_dir, target_dir):
    if os.path.abspath(source_dir) == os.path.abspath(target_dir):
        return
    if not os.path.isdir(source_dir) or not os.path.isdir(target_dir):
        return
    for filename in os.listdir(source_dir):
        if not filename.lower().endswith(".ttf"):
            continue
        source_path = os.path.join(source_dir, filename)
        target_path = os.path.join(target_dir, filename)
        if os.path.isfile(source_path) and not os.path.exists(target_path):
            shutil.copy2(source_path, target_path)

os.makedirs(font_assets_dir, exist_ok=True)
sync_font_assets(font_assets_bundled_dir, font_assets_dir)

font_file_names = [
    f
    for f in os.listdir(font_assets_dir)
    if os.path.isfile(os.path.join(font_assets_dir, f)) and f.endswith(".ttf")
]
# sentry部分 7.7
# 桌面版由 desktop_main.py 设 SENTRY_DSN="" 关闭上报，避免把用户本地错误发到线上项目
_sentry_dsn = os.getenv(
    "SENTRY_DSN",
    "https://ed22d5c0e3584faeb4ae0f67d19f68aa@o4505255803551744.ingest.sentry.io/4505485583253504",
)
if _sentry_dsn:
    sentry_sdk.init(
        dsn=_sentry_dsn,
        integrations=[
            StarletteIntegration(),
            FastApiIntegration(),
        ],
        # Set traces_sample_rate to 1.0 to capture 100%
        # of transactions for performance monitoring.
        # We recommend adjusting this value in production.
        traces_sample_rate=1.0,
    )

# 启动计划任务线程, 定时清理
schedule_clean.start_schedule_thread()

# 创建一个logger
logger = logging.getLogger(__name__)

# 设置日志级别
logger.setLevel(logging.DEBUG)

# 创建 console handler，并设置级别为 DEBUG
ch = logging.StreamHandler()
ch.setLevel(logging.DEBUG)

# 创建 file handler，并设置级别为 DEBUG
# LOG_DIR 供桌面版指向可写数据目录；仓库内运行时仍是 backend/logs
# 显式指定 utf-8：Windows 上 FileHandler 默认用 ANSI 代码页，中文日志会写坏
log_dir = os.getenv("LOG_DIR", "logs")
os.makedirs(log_dir, exist_ok=True)
fh = logging.FileHandler(os.path.join(log_dir, "app.log"), encoding="utf-8")
fh.setLevel(logging.DEBUG)

# 创建 formatter
formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")

# 把 formatter 添加到 ch 和 fh
ch.setFormatter(formatter)
fh.setFormatter(formatter)

# 把 ch 和 fh 添加到 logger
logger.addHandler(ch)
logger.addHandler(fh)

app = FastAPI()

# 桌面版由 desktop_main.py 设成本应用窗口的源（http://127.0.0.1:<port>）。
# 前端与后端同源、本来就不依赖 CORS，所以桌面版把白名单收紧到这一个来源；
# Web 部署不设该变量，沿用原来的宽松配置。
_allowed_origin = os.getenv("HANDWRITING_ALLOWED_ORIGIN", "")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[_allowed_origin] if _allowed_origin else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _origin_of(url):
    """从 URL 里取出 scheme://host:port，取不到返回 None。"""
    match = re.match(r"^https?://[^/]+", url or "")
    return match.group(0) if match else None


def foreign_origin(origin_header, referer_header, sec_fetch_site=None):
    """请求来自本应用之外的站点时返回该来源（或 "cross-site"），否则返回 None。

    CORS 白名单只决定浏览器能否「读」响应，不阻止请求被发出，所以必须再主动拒绝：
    用户浏览任意网页时，那个页面可以往 127.0.0.1 发简单请求驱动本地渲染，甚至用
    <img> / <script> 这类跨源 GET 把任务结果消费掉（result 接口会 pop 掉任务）。

    判断依据三条：Origin（跨源请求一定有，表单 POST 也带）、Referer（可能被
    Referrer-Policy 去掉）、以及 Sec-Fetch-Site —— 跨源 GET 可能两个都没有，
    但现代浏览器会带上这个头标明发起方：同源是 same-origin、别的站点是 cross-site、
    用户直接输网址是 none。同源 GET 三条都不命中，放行。
    """
    if not _allowed_origin:
        return None
    if sec_fetch_site == "cross-site":
        return origin_header or referer_header or "cross-site"
    origin = origin_header or _origin_of(referer_header)
    if origin and origin != _allowed_origin:
        return origin
    return None


if _allowed_origin:

    @app.middleware("http")
    async def reject_foreign_origin(request: Request, call_next):
        source = foreign_origin(
            request.headers.get("origin"),
            request.headers.get("referer"),
            request.headers.get("sec-fetch-site"),
        )
        if source:
            logger.warning("拒绝跨站请求: %s -> %s", source, request.url.path)
            return JSONResponse(
                status_code=403,
                content={"status": "fail", "message": "跨站请求被拒绝"},
            )
        return await call_next(request)


# 自定义 422 错误响应，把字段名提取出来让前端更易读
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    missing_fields = []
    invalid_fields = []
    for err in exc.errors():
        loc = ".".join(str(l) for l in err["loc"] if l not in ("body", "query", "path"))
        if err["type"] in ("missing", "value_error.missing"):
            missing_fields.append(loc)
        else:
            invalid_fields.append(f"{loc}: {err['msg']}")

    if missing_fields:
        message = f"缺少必填字段: {', '.join(missing_fields)}"
    else:
        message = f"字段验证失败: {', '.join(invalid_fields)}"

    return JSONResponse(
        status_code=422,
        content={
            "status": "fail",
            "message": message,
            "errors": [
                {"field": ".".join(str(l) for l in e["loc"] if l not in ("body", "query", "path")),
                 "message": e["msg"]}
                for e in exc.errors()
            ],
        },
    )

# 设置Flask app的logger级别
# app.logger.setLevel(logging.DEBUG)


SECRET_KEY = "437d75c5af744b76607fe862cf8a5a368519aca486d62c5fa69ba42c16809z88"
# app.config["SECRET_KEY"] = SECRET_KEY
# app.config["SESSION_COOKIE_SECURE"] = True
# app.config["SESSION_COOKIE_SAMESITE"] = "None"
# app.config["MAX_CONTENT_LENGTH"] = 128 * 1024 * 1024
# app.permanent_session_lifetime = timedelta(minutes=5000000)
# app.config["SESSION_TYPE"] = "filesystem"  # 设置session存储方式为文件
# Session(app)  # 初始化扩展，传入应用程序实例
limiter = Limiter(key_func=get_remote_address, default_limits=["1000 per 5 minute"])
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# 2026-11-30 issue #115：没有背景图、也没填宽高时，按文字实际内容自动裁切页面。
# 宽度沿用前端默认页宽（A4 @300dpi 的比例）；高度 = 行数 × 行距 + 上下边距，
# 超过 AUTO_PAGE_MAX_HEIGHT 就退回整页排版，由 handright 正常分页，
# 避免长文本生成一张几万像素高的巨图。
# 这两个值必须与 frontend/src/utils/pageLimit.mjs 里页数估算的缺省值保持一致。
AUTO_PAGE_DEFAULT_WIDTH = 2481
AUTO_PAGE_MAX_HEIGHT = 3507


def parse_page_dimension(value) -> Optional[int]:
    """把表单里的宽/高解析成整数；空串、None 与非法值都按“未提供”处理。

    2026-11-30 issue #115：宽高解析现在早于分支执行，背景图路径根本不用宽高，
    不能因为客户端顺手传了非法值就让任务失败（旧代码只在这条路径用得到宽高时才解析）。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


# 创建一个新的白色图片，并添加间隔的线条作为背景
def create_notebook_image(
    width,
    height,
    line_spacing,
    top_margin,
    bottom_margin,
    left_margin,
    right_margin,
    font_size,
    isUnderlined,
    transparent=False,
    include_last_rule=False,
):
    if transparent:
        # 透明导出只要笔画：纸张连同横线都不要，整张画布 alpha 为 0
        return Image.new("RGBA", (width, height), (0, 0, 0, 0))

    image = Image.new("RGB", (width, height), "white")

    if isUnderlined == "true":
        draw = ImageDraw.Draw(image)
        # todo  这个距离的原理不清楚7.15
        y = top_margin + line_spacing  # 开始的y坐标设为顶部边距加字体大小
        # bottom_margin -= line_spacing
        # 2026-11-30 issue #115：自动裁切时高度正好是「行数×行距+上下边距」，
        # 最后一行横线恰好落在 height - bottom_margin 上；严格小于会把它漏掉，
        # 单行页甚至一条横线都没有。只有自动裁切路径打开这个开关，显式尺寸行为不变。
        last_rule = height - bottom_margin
        if include_last_rule:
            # 下边距为 0 时最后一条线正好落在 height 上，最后一行像素是 height-1；
            # 边界本身留在 height，绘制坐标再夹进图片内。
            last_rule = min(last_rule, height)
        while y < last_rule or (include_last_rule and y == last_rule):
            rule_y = min(y, height - 1) if include_last_rule else y
            draw.line((left_margin, rule_y, width - right_margin, rule_y), fill="black")
            y += line_spacing  # 每次循环，y坐标增加行间距
        # draw.line((left_margin, y, width - right_margin, y), fill="black")
    return image


def create_handwriting_template(background, font, data, transparent_background):
    """按表单参数构造 handright 模板。

    2026-11-30 issue #115：自动高度需要先用一个“一行高”的模板量行数、再用正式
    尺寸的模板渲染，所以把构造逻辑抽出来，两处共用同一套参数。
    """
    return Template(
        background=background,
        font=font,
        # 透明画布是 RGBA，handright 按通道数推出的默认 fill 是 (0, 0, 0, 0)，
        # 笔画会完全透明，这里显式给不透明的黑色
        fill=(0, 0, 0, 255) if transparent_background else None,
        line_spacing=int(data["line_spacing"]),  # + int(data["font_size"])
        # fill=ast.literal_eval(data["fill"])[:3],  # Ignore the alpha value
        # fill=(0),#如果feel是只有一个颜色的话那么在改变墨水的时候会导致R变化而GB不变化,颜色会变红 9.17
        left_margin=int(data["left_margin"]),
        top_margin=int(data["top_margin"]),
        right_margin=int(data["right_margin"]) - int(data["word_spacing"]) * 2,
        bottom_margin=int(data["bottom_margin"]),
        word_spacing=int(data["word_spacing"]),
        line_spacing_sigma=int(data["line_spacing_sigma"]),  # 行间距随机扰动
        font_size_sigma=int(data["font_size_sigma"]),  # 字体大小随机扰动
        word_spacing_sigma=int(data["word_spacing_sigma"]),  # 字间距随机扰动
        # Keep handright's full default end_chars set so closing punctuation,
        # such as right quotes, stays on the previous line.
        perturb_x_sigma=int(data["perturb_x_sigma"]),  # 笔画横向偏移随机扰动
        perturb_y_sigma=int(data["perturb_y_sigma"]),  # 笔画纵向偏移随机扰动
        perturb_theta_sigma=float(data["perturb_theta_sigma"]),  # 笔画旋转偏移随机扰动
        strikethrough_probability=float(
            data["strikethrough_probability"]
        ),  # 删除线概率
        strikethrough_length_sigma=float(
            data["strikethrough_length_sigma"]
        ),  # 删除线长度随机扰动
        strikethrough_width_sigma=float(
            data["strikethrough_width_sigma"]
        ),  # 删除线宽度随机扰动
        strikethrough_angle_sigma=float(
            data["strikethrough_angle_sigma"]
        ),  # 删除线角度随机扰动
        strikethrough_width=float(data["strikethrough_width"]),  # 删除线宽度
        ink_depth_sigma=float(data["ink_depth_sigma"]),  # 墨水深度随机扰动
    )


def _docx_paragraph_text(paragraph):
    """取 w:p 元素的文字，顺带收进超链接与修订插入里的 run。

    2026-10-21：python-docx 0.8.11 的 paragraph.text 只认段落的直属 w:r，
    w:hyperlink / w:ins 里的文字会被整段丢掉（一份带链接的文档会少字且不报错），
    这里按文档顺序把它们的文字一并取出。
    """
    from docx.oxml.ns import qn

    def run_text(run):
        parts = []
        for node in run:
            if node.tag == qn("w:t"):
                parts.append(node.text or "")
            elif node.tag == qn("w:tab"):
                parts.append(" ")
            elif node.tag in (qn("w:br"), qn("w:cr")):
                parts.append("\n")
        return "".join(parts)

    inline_wrappers = tuple(
        qn(tag) for tag in ("w:hyperlink", "w:ins", "w:smartTag", "w:sdt", "w:fldSimple")
    )
    parts = []
    for child in paragraph.iterchildren():
        if child.tag == qn("w:r"):
            parts.append(run_text(child))
        elif child.tag in inline_wrappers:
            # w:sdt（内容控件）与 w:fldSimple（域）把可见文字包在更深的层里，顺着取；
            # 删除的修订文字用的是 w:delText，不会被带进来
            for run in child.iter(qn("w:r")):
                parts.append(run_text(run))
    return "".join(parts)


def _docx_unwrapped(container, tag):
    """按文档顺序取出 container 下的 tag 元素，内容控件包着的往下拆一层"""
    from docx.oxml.ns import qn

    for child in container:
        if child.tag == tag:
            yield child
        elif child.tag == qn("w:sdt"):
            # 内容控件不只能包正文，也能包整行（w:sdtRow）或整格（w:sdtCell）
            sdt_content = child.find(qn("w:sdtContent"))
            if sdt_content is not None:
                yield from _docx_unwrapped(sdt_content, tag)


def _docx_block_lines(container, lines):
    """按文档顺序收集段落与表格，表格的一行输出成一行文字"""
    from docx.oxml.ns import qn

    for child in container:
        if child.tag == qn("w:p"):
            lines.append(_docx_paragraph_text(child))
        elif child.tag == qn("w:sdt"):
            # 块级内容控件会把段落、表格整个包进 w:sdtContent
            sdt_content = child.find(qn("w:sdtContent"))
            if sdt_content is not None:
                _docx_block_lines(sdt_content, lines)
        elif child.tag == qn("w:tbl"):
            # 这里直接按 w:tc 取单元格，不用 python-docx 的 row.cells：
            # 它会把横向合并的格子重复返回，而竖向合并的续格带着空文字也照样返回
            for tr in _docx_unwrapped(child, qn("w:tr")):
                cell_lines_list = []
                for tc in _docx_unwrapped(tr, qn("w:tc")):
                    tc_pr = tc.find(qn("w:tcPr"))
                    v_merge = tc_pr.find(qn("w:vMerge")) if tc_pr is not None else None
                    # w:vMerge 不写 val 时默认就是 continue（竖向合并的续格），
                    # 文字在上面那个起始格里，跳过它免得每行重复一遍
                    if v_merge is not None and v_merge.get(qn("w:val"), "continue") == "continue":
                        continue
                    cell_lines = []
                    _docx_block_lines(tc, cell_lines)
                    # 单元格里可能有多个段落、段内换行或嵌套表格的几行：逐行保留，
                    # 再由下面按行号把各列拼起来，行不会挤成一行
                    cell_lines = [
                        part.strip() for line in cell_lines for part in line.split("\n")
                    ]
                    # 连续换行会在中间留下空行，它是列对齐的占位，不能丢；
                    # 只有首尾的空行去掉，免得单元格开头/结尾的空段落把整行推偏
                    while cell_lines and not cell_lines[0]:
                        cell_lines.pop(0)
                    while cell_lines and not cell_lines[-1]:
                        cell_lines.pop()
                    cell_lines_list.append(cell_lines)
                row_height = max((len(cell) for cell in cell_lines_list), default=0)
                for index in range(row_height):
                    parts = [cell[index] for cell in cell_lines_list if index < len(cell)]
                    # 整行都是空占位时不输出，但空占位不会让后面的行往前挪
                    if any(parts):
                        lines.append(" ".join(part for part in parts if part))


def read_docx(file_path):
    from docx import Document

    document = Document(file_path)
    # 必须保留段落换行：正文里的 "---"（分页）与 ">>>"（右对齐）是按行匹配的标记，
    # 用空格拼接会把整篇压成一行，标记永远不生效，而且不会报任何错
    lines = []
    _docx_block_lines(document.element.body, lines)
    return "\n".join(lines)


import pypandoc

# 桌面版不自动下载 pandoc（会联网拉 msi 并调 msiexec），改用 python-docx 兜底
_pandoc_available = False
try:
    # 1. 尝试获取 Pandoc 版本
    # 如果系统里已经安装了（比如你在 Dockerfile 里用 apt-get 装了），这里会成功
    version = pypandoc.get_pandoc_version()
    print(f"Pandoc found: {version}")
    _pandoc_available = True

except OSError:
    if DESKTOP_MODE:
        print("Pandoc not found. Falling back to python-docx.")
    else:
        # 2. 如果报错说找不到，说明没装，开始自动下载
        print("Pandoc not found. Downloading...")
        try:
            pypandoc.download_pandoc()
            print("Pandoc downloaded successfully.")
            _pandoc_available = True
        except Exception as exc:  # noqa: BLE001 下载失败不应阻断启动
            print(f"Pandoc download failed: {exc}. Falling back to python-docx.")


def _docx_has_table(file_path):
    from docx import Document
    from docx.oxml.ns import qn

    return next(Document(file_path).element.body.iter(qn("w:tbl")), None) is not None


def convert_docx_to_text(docx_file_path):
    # 转换文件为纯文本格式，并返回转换后的文本内容
    # 2026-10-21：pandoc 的 plain writer 会把表格画成一行行横线（"  ----------..."），
    # 这些行正好命中分页标记 _PAGE_BREAK_RE（只含 3 个以上横线的行），
    # 于是文档里有几个表格就多出几处分页，单元格之间还夹着大段对齐空格。
    # 带表格的文档改用自己的提取，逐行输出单元格文字。
    if _pandoc_available and not _docx_has_table(docx_file_path):
        return pypandoc.convert_file(docx_file_path, 'plain')
    if not _pandoc_available:
        logger.warning(
            "pandoc 不可用，改用 python-docx 提取 %s（保留段落换行与表格文字，列表符号等格式会丢失）",
            docx_file_path,
        )
    return read_docx(docx_file_path)


def read_pdf(file_path):
    import PyPDF2

    text = ""
    with open(file_path, "rb") as pdf_file_obj:
        pdf_reader = PyPDF2.PdfReader(pdf_file_obj)
        for page_num in range(len(pdf_reader.pages)):
            page_obj = pdf_reader.pages[page_num]
            text += page_obj.extract_text()
    return text


# A line containing only three or more dashes forces a new page.
_PAGE_BREAK_RE = re.compile(r"(?m)^[ \t]*-{3,}[ \t]*$")

# A line prefixed with ">>>" is right-aligned. One optional following space is
# part of the marker and is removed before rendering.
_RIGHT_ALIGN_RE = re.compile(r"^[ \t]*>>>[ \t]?")


def _make_right_aligner(template):
    """返回逐行右对齐函数；不是 ``>>>`` 行时返回 None。

    2026-10-31：从 apply_right_align 拆出来，供 _wrap_text 逐行调用，让右对齐
    行不再经过按词断行。
    """
    font = template.get_font()
    word_spacing = template.get_word_spacing()
    width = template.get_size()[0]
    usable_width = (
        width - template.get_left_margin() - template.get_right_margin()
    )
    last_glyph_start_limit = usable_width - font.size

    def advance(char):
        left, _, right, _ = font.getbbox(char)
        return (right - left) + word_spacing

    pad_unit = advance("　")

    def align(line):
        marker = _RIGHT_ALIGN_RE.match(line)
        if not marker:
            return None

        content = line[marker.end():]
        if not content:
            return ""

        # Handright decides whether to wrap before drawing each glyph. Its
        # threshold reserves one nominal font-size cell at the right edge.
        # Negative word spacing can make an advance negative, so the furthest
        # glyph start is not necessarily the final glyph's start.
        prefix_width = 0
        max_prefix_width = 0
        for char in content:
            max_prefix_width = max(max_prefix_width, prefix_width)
            prefix_width += advance(char)
        available_padding = last_glyph_start_limit - max_prefix_width

        if pad_unit > 0 and available_padding > 0:
            # Handright perturbs glyph sizes and spacing during rendering. Keep
            # one full-width cell free so small variations do not wrap the last
            # character onto a new line.
            pad_count = max(0, int(available_padding // pad_unit) - 1)
        else:
            pad_count = 0

        return "　" * pad_count + content

    return align


def apply_right_align(text, template):
    """Replace right-align markers with full-width-space padding."""
    if ">>>" not in text:
        return text

    align = _make_right_aligner(template)
    output = []
    aligned_count = 0

    for line in text.split("\n"):
        aligned = align(line)
        if aligned is None:
            output.append(line)
            continue
        output.append(aligned)
        aligned_count += 1

    if aligned_count:
        logger.info("right-align applied to %s line(s)", aligned_count)
    return "\n".join(output)


def apply_word_wrap(text, template, log=True):
    """按空白整体换行英文单词，避免 handright 把单词从中间截断。

    2026-10-25：handright 逐字判断笔位，英文单词会被拦腰截断，行首也可能落下
    标点。这里先算好断行位置并插入显式换行，边距、字号、行距仍按原来的规则
    走：每个换行点都是 handright 本来就会（或稍早）换行的位置。
    """
    font = template.get_font()
    word_spacing = template.get_word_spacing()
    width = template.get_size()[0]
    # 2026-10-25：handright 在笔位越过这个上限时换行，右边缘预留一个字宽。
    max_width = (
        width - template.get_left_margin() - template.get_right_margin() - font.size
    )
    if max_width <= 0:
        return text

    def advance(char):
        left, _, right, _ = font.getbbox(char)
        return (right - left) + word_spacing

    # 2026-10-25：handright 会对每个字的字距做随机扰动，判断单词是否放得下时
    # 留一点余量，否则扰动会把它推过上限，又被 handright 拆开。
    word_spacing_sigma = template.get_word_spacing_sigma()
    font_size_sigma = template.get_font_size_sigma()
    word_margin = max(0.0, 2.0 * word_spacing_sigma)

    # 2026-10-31：逐字推进的扰动会累积。宽字符断点必须比 handright 的实际断点
    # 早一点，否则最后一个字会被 handright 挪到下一行，再撞上这里插入的硬换行，
    # 变成孤零零的一行。按 3 倍标准差估计一行内的累计漂移。
    def drift_margin(x, count):
        spacing = 3.0 * math.sqrt(count + 1) * word_spacing_sigma
        size = (
            3.0 * font_size_sigma * math.sqrt(max(x, 0.0) / font.size)
            if font.size
            else 0.0
        )
        return spacing + size

    # 2026-10-31：涂改功能会在随机位置先多画一个字（可能抽到换行符或宽字符，
    # 宽度约等于一个字号，还会叠加字号扰动与字距）。一行里偶尔会抽中两个，
    # 按 1.5 个字宽预留；那一下的推进不计入上面的漂移估计。
    stray_margin = 0.0
    if template.get_strikethrough_probability() > 0:
        stray_margin = (
            1.5 * font.size
            + 2.0 * font_size_sigma
            + max(0.0, float(word_spacing))
            + 4.0
        )

    wrapped = break_lines(
        text,
        advance,
        max_width,
        word_margin=word_margin,
        drift_margin=drift_margin,
        stray_margin=stray_margin,
    )
    if log and wrapped != text:
        logger.info(
            "word-aware wrapping: %s line(s) -> %s line(s)",
            text.count("\n") + 1,
            wrapped.count("\n") + 1,
        )
    return wrapped


def _wrap_text(text, template):
    """逐行排版：右对齐行已经由 apply_right_align 排好，不再按词重排。

    2026-10-31：右对齐行补的是全角空格，只保证最后一个字的起点在上限内；
    按词断行要求整个词结束在上限内，会把签名末尾的单词推到下一行，右对齐
    随之失效。
    """
    align = _make_right_aligner(template)
    output = []
    for line in text.split("\n"):
        aligned = align(line)
        if aligned is None:
            output.append(apply_word_wrap(line, template, log=False))
        else:
            output.append(aligned)
    return "\n".join(output)


def split_text_pages(text, template):
    """按手动分页标记把文本切成逐页的文本；每页已完成右对齐与英文断行。

    2026-11-30 issue #115：自动计算页面高度前要先拿到逐页文本，再交给 handright
    排版数行数，所以从 handwrite_with_page_breaks 里拆出来。
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    # 2026-10-25：先按原始文本切分页，再对每个分块断行。如果先断行，段落末尾
    # 的 "---" 可能被挤到单独一行，误命中分页标记，凭空多出一页。
    # 2026-10-31：分页在未对齐的原文上切，右对齐与断行改由 _wrap_text 逐行处理，
    # 避免右对齐行被二次断行。
    if not _PAGE_BREAK_RE.search(normalized):
        return [_wrap_text(normalized, template)]

    raw_chunks = _PAGE_BREAK_RE.split(normalized)
    chunks = []
    for index, chunk in enumerate(raw_chunks):
        # Splitting a marker-only line leaves one delimiter newline on each
        # side. Remove exactly those two newlines, preserving any additional
        # blank lines the user intentionally placed around the page break.
        if index > 0 and chunk.startswith("\n"):
            chunk = chunk[1:]
        if index < len(raw_chunks) - 1 and chunk.endswith("\n"):
            chunk = chunk[:-1]
        if chunk.strip():
            chunks.append(_wrap_text(chunk, template))
    logger.info("manual page break detected: %s chunk(s)", len(chunks))
    return chunks


def measure_text_line_counts(chunks, template, seeds):
    """数出每页排版实际需要多少行。

    2026-11-30 issue #115：把页面高度设成刚好一行时，handright 每画一行就换页，
    数页数就是行数。mapper 直接返回页面、不渲染笔画，所以这一步只做排版，很便宜。
    正式渲染除了传同一组 seeds，还要在每次 handwrite 前用同一个 seed 重置全局
    random —— handright 挑“错字”用的是模块级全局 RNG，不受 seed 参数控制；
    不重置的话两次排版选中的错字不同，英文/混合文本的字宽差异会让行数差一行，
    最后一行就溢出到下一页。用完恢复原来的全局状态，不影响其它代码。
    """
    counts = []
    saved_state = random.getstate()
    try:
        for chunk, seed in zip(chunks, seeds):
            random.seed(seed)
            pages = handwrite(
                chunk,
                template,
                seed=seed,
                mapper=lambda renderer, pages: pages,
            )
            counts.append(sum(1 for _ in pages))
    finally:
        random.setstate(saved_state)
    return counts


def _render_pages_with_seeds(chunks, template, seeds):
    """按页渲染，并在每页开始前用该页的 seed 重置全局 random。

    重置全局 random 的原因见 measure_text_line_counts：测量与渲染必须连
    “涂改选中的错字”都保持一致，否则行数可能差一行。
    """
    saved_state = random.getstate()
    try:
        for chunk, seed in zip(chunks, seeds):
            random.seed(seed)
            yield from handwrite(chunk, template, seed=seed)
    finally:
        random.setstate(saved_state)


def handwrite_with_page_breaks(text, template, seeds=None):
    """Render text while honoring manual page-break and alignment markers."""
    chunks = split_text_pages(text, template)
    if not chunks:
        return handwrite("", template)
    if seeds is None and len(chunks) == 1:
        # 没有分页符时保持原来的返回类型（handwrite 的惰性迭代器）
        return handwrite(chunks[0], template)
    if seeds is None:
        return itertools.chain.from_iterable(
            handwrite(chunk, template) for chunk in chunks
        )
    return _render_pages_with_seeds(chunks, template, seeds)


def handle_exceptions(f):
    @wraps(f)
    async def decorated_function(*args, **kwargs):
        try:
            return await f(*args, **kwargs)
        except Exception as e:
            logger.info("An error occurred during the request: %s", e)
            return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

    return decorated_function


# WebSocket 推送（仍需内存存储，仅同进程有效）
task_websocket_connections: dict[str, set[WebSocket]] = {}
task_websocket_connections_lock = asyncio.Lock()

# 同时执行的上限——控制 generate_handwriting_impl 的真正并发数
# 超出部分在 semaphore 处排队等待，避免 CPU 密集任务互相挤占
MAX_CONCURRENT_EXECUTIONS = 2
_generation_semaphore = asyncio.Semaphore(MAX_CONCURRENT_EXECUTIONS)


def build_task_status_payload(
    task_id: str, task: Optional[GenerationTask] = None
) -> Optional[dict[str, Any]]:
    if task is None:
        task = get_generation_task(task_id)
    if task is None:
        return None
    queue_metrics = get_generation_queue_metrics(task_id)
    return {
        "status": "success",
        "task_id": task_id,
        "task_status": task.get("status"),
        "task_stage": task.get("stage"),
        "task_message": task.get("message"),
        "task_progress": task.get("progress"),
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "error_message": task.get("error_message"),
        "queue_pending_count": queue_metrics.get("queue_pending_count"),
        "queue_ahead_count": queue_metrics.get("queue_ahead_count"),
        "processing_count": queue_metrics.get("processing_count"),
        "active_task_count": queue_metrics.get("active_task_count"),
    }


async def register_task_websocket(task_id, websocket):
    async with task_websocket_connections_lock:
        if task_id not in task_websocket_connections:
            task_websocket_connections[task_id] = set()
        task_websocket_connections[task_id].add(websocket)


async def unregister_task_websocket(task_id, websocket):
    async with task_websocket_connections_lock:
        sockets = task_websocket_connections.get(task_id)
        if sockets is None:
            return
        sockets.discard(websocket)
        if len(sockets) == 0:
            task_websocket_connections.pop(task_id, None)


async def push_task_status_update(task_id):
    task = get_generation_task(task_id)
    if task is None:
        return
    payload = build_task_status_payload(task_id, task=task)
    if payload is None:
        return
    async with task_websocket_connections_lock:
        sockets = list(task_websocket_connections.get(task_id, set()))
    if len(sockets) == 0:
        return

    dead_sockets = []
    for socket in sockets:
        try:
            await socket.send_json(payload)
        except Exception:
            dead_sockets.append(socket)

    if dead_sockets:
        async with task_websocket_connections_lock:
            current_sockets = task_websocket_connections.get(task_id, set())
            for socket in dead_sockets:
                current_sockets.discard(socket)
            if len(current_sockets) == 0 and task_id in task_websocket_connections:
                task_websocket_connections.pop(task_id, None)


def model_to_dict(model):
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_none=True)
    return model.dict(exclude_none=True)


async def generate_handwriting_impl(
    base_url: str,
    params: GenerateHandwritingParams,
    background_image: Union[UploadFile, str, bytes] = File(None),
    font_file: Union[UploadFile, str, bytes] = File(None),
    progress_hook=None,
):
    def report_progress(stage, message, progress):
        if progress_hook is not None:
            progress_hook(stage=stage, message=message, progress=progress)

    report_progress("validating", "正在校验参数", 5)
    # 归一化：前端可能发字符串 "null"，需要转成 Python None
    if isinstance(background_image, str):
        background_image = None
    if isinstance(font_file, str):
        font_file = None
    # 把所有 form 字段收拢成 data dict，方便后续代码不大改
    data = model_to_dict(params)

    report_progress("system_check", "正在检查服务器负载", 10)
    cpu_usage = psutil.cpu_percent(interval=1)  # 获取 CPU 使用率，1 秒采样间隔
    # 2026-09-29: 阈值可配置，E2E 测试在开发机上跑时 CPU 常被 webpack/浏览器占满，
    # 会把 429 当成任务结果回放给前端，测试里用 CPU_USAGE_LIMIT=100 放宽
    cpu_usage_limit = float(os.getenv("CPU_USAGE_LIMIT", "90"))
    if cpu_usage > cpu_usage_limit:
        # 如果 CPU 使用率超过阈值，返回提醒
        return JSONResponse(
            {
                "status": "waiting",
                "message": f"CPU usage is too high. Please wait and try again. current cpu_usage: {cpu_usage}%",
            },
            status_code=429,
        )  # HTTP 429: Too Many Requests
    # logger.info("已经进入generate_handwriting")
    if enable_user_auth.lower() == "true":
        # session auth 已移除，如需恢复请使用 JWT 或 cookie
        pass
    # try:
    # 先获取 form 数据
    if len(data["text"]) > 10000 and (
        base_url == "https://handwrite.sixiangjia.de/"
        or base_url == "https://handwrite.sixiangjia.de/"
    ):
        # 请自己构建应用来运行而不是使用这个网页
        return JSONResponse(
            {
                "status": "error",
                "message": "The text is too long to process. If you want to use this service, please build your own application.",
            },
            status_code=500,
        )
    # 2026-11-30 issue #115：空文本以前会在各条路径下渲染出 0 页，任务却是
    # completed、返回 200 + 空 ZIP；自动裁切上线后更容易撞到。统一改成明确的 400。
    if not data["text"].strip():
        return JSONResponse(
            {"status": "fail", "message": "Text is required"},
            status_code=400,
        )
    # 透明背景导出：只保留笔画，不要纸张和背景图。PDF 没有 alpha 通道，
    # 这条路径忽略该开关，仍然按原来的白纸输出。
    transparent_background = (
        data.get("transparent_background", "false").lower() == "true"
        and data["pdf_save"] != "true"
    )

    # 2026-11-30 issue #115：宽高与背景图的组合分三种情况，背景图放在字体之后处理，
    # 因为自动高度要先用字体排版量行数。
    #   1. 宽高都给了        → 按给定尺寸新建笔记本背景（显式尺寸优先，忽略背景图）
    #   2. 只缺一部分尺寸    → 缺的宽度用默认页宽，缺的高度按文字内容算
    #   3. 有背景图          → 沿用背景图的尺寸
    width = parse_page_dimension(data.get("width"))
    height = parse_page_dimension(data.get("height"))

    text_to_generate = data["text"]

    # Conditionally adjust spacing for English text based on user setting
    if data.get("enableEnglishSpacing", "false").lower() == "true":
        # Only apply to English words, leave Chinese text unchanged
        import re

        def replace_english_spaces(text):
            """Replace single spaces with double spaces only for English text, preserving all other whitespace"""
            # Pattern to identify English characters (including common punctuation, hyphens, underscores)
            english_pattern = r'^[a-zA-Z0-9.,!?;:\'\"()\-_]+$'

            # Split by lines to preserve newlines
            lines = text.split('\n')
            processed_lines = []

            for line in lines:
                # Only process spaces within each line, preserve tabs and other whitespace
                # Split only on spaces (not all whitespace)
                parts = line.split(' ')
                if len(parts) <= 1:
                    # No spaces in this line, keep as is
                    processed_lines.append(line)
                    continue

                result = []
                for i, part in enumerate(parts):
                    result.append(part)

                    # If this isn't the last part, check if we should add double space
                    if i < len(parts) - 1:
                        current_is_english = bool(re.match(english_pattern, part)) if part.strip() else False
                        next_is_english = bool(re.match(english_pattern, parts[i + 1])) if parts[i + 1].strip() else False

                        # Add double space only if both current and next parts are English
                        if current_is_english and next_is_english:
                            result.append('  ')  # Double space
                        else:
                            result.append(' ')   # Single space

                processed_lines.append(''.join(result))

            # Rejoin with newlines to preserve line structure
            return '\n'.join(processed_lines)

        text_to_generate = replace_english_spaces(text_to_generate)

    # if data["preview"] == "true":
    #     # 截短字符，只生成一面
    #     preview_length = 300  # 可以调整为所需的预览长度
    #     text_to_generate = text_to_generate[:preview_length]
    logger.info(f"text_to_generate: {text_to_generate}")
    # 从表单中获取字体文件并处理 7.4
    if font_file is not None:
        report_progress("prepare_font", "正在加载字体文件", 20)
        if isinstance(font_file, (bytes, bytearray)):
            font_bytes = font_file
        else:
            font_bytes = await font_file.read()
        font = ImageFont.truetype(io.BytesIO(font_bytes), size=int(data["font_size"]))
    else:
        report_progress("prepare_font", "正在读取系统字体", 20)
        font_option = data["font_option"]
        logger.info(f"font_option: {font_option}")
        logger.info(f"font_file_names: {font_file_names}")
        if font_option in font_file_names:
            # 确定字体文件的完整路径
            font_path = os.path.join(font_assets_dir, font_option)
            logger.info(f"font_path: {font_path}")
            # 打开字体文件并读取其内容为字节
            with open(font_path, "rb") as f:
                font_content = f.read()
            # 通过 io.BytesIO 创建一个 BytesIO 对象，然后使用 ImageFont.truetype 从字节中加载字体
            font = ImageFont.truetype(
                io.BytesIO(font_content), size=int(data["font_size"])
            )
        else:
            return JSONResponse(
                {
                    "status": "fail",
                    "message": "Missing  fontfile.",
                },
                status_code=400,
            )

    line_spacing = int(data.get("line_spacing", 30))
    top_margin = int(data.get("top_margin", 0))
    bottom_margin = int(data.get("bottom_margin", 0))
    left_margin = int(data.get("left_margin", 0))
    right_margin = int(data.get("right_margin", 0))
    font_size = int(data.get("font_size", 0))
    isUnderlined = data.get("isUnderlined", False)

    # 自动高度时逐页排版用的随机种子；None 表示沿用原来的“不给种子”行为
    render_seeds = None

    if width is not None and height is not None:
        # 显式宽高优先（原有行为）
        report_progress("prepare_background", "正在创建背景图", 30)
        background_image_obj = create_notebook_image(
            width,
            height,
            line_spacing,
            top_margin,
            bottom_margin,
            left_margin,
            right_margin,
            font_size,
            isUnderlined,
            transparent=transparent_background,
        )
    elif background_image is not None:
        # 否则使用用户上传的背景图像
        report_progress("prepare_background", "正在读取背景图", 30)
        if isinstance(background_image, (bytes, bytearray)):
            image_data = io.BytesIO(background_image)
        else:
            image_data = io.BytesIO(await background_image.read())

        # 使用 PIL 打开图像
        try:
            background_image_obj = Image.open(image_data)

            if transparent_background:
                # 透明导出不关心背景图的内容，只沿用它的尺寸
                background_image_obj = Image.new(
                    "RGBA", background_image_obj.size, (0, 0, 0, 0)
                )
            # 如果图像包含 Alpha 通道（模式为 'RGBA' 或 'LA'），则去除 Alpha 通道
            elif background_image_obj.mode in ("RGBA", "LA"):
                # 将图像转换为 'RGB' 模式
                background_image_obj = background_image_obj.convert("RGB")

        except IOError:
            return JSONResponse(
                {"status": "error", "message": "Invalid image format"}, status_code=400
            )
    else:
        # 2026-11-30 issue #115：既没有完整尺寸也没有背景图 —— 按文字内容裁切页面。
        # 宽度用默认页宽，高度按“行数 × 行距 + 上下边距”算；行数交给 handright
        # 自己的排版数出来（measure_text_line_counts），和正式渲染用同一组随机种子。
        width = AUTO_PAGE_DEFAULT_WIDTH if width is None else width
        line_height = top_margin + line_spacing + bottom_margin
        if height is None:
            report_progress("prepare_background", "正在按文字内容计算页面高度", 30)
            measure_template = create_handwriting_template(
                create_notebook_image(
                    width,
                    line_height,
                    line_spacing,
                    top_margin,
                    bottom_margin,
                    left_margin,
                    right_margin,
                    font_size,
                    False,
                ),
                font,
                data,
                transparent_background=False,
            )
            chunks = split_text_pages(text_to_generate, measure_template)
            render_seeds = [uuid4().hex for _ in chunks]
            line_counts = measure_text_line_counts(
                chunks, measure_template, render_seeds
            )
            # 空文本按一行算，免得高度低于 handright 的下限
            content_lines = max(line_counts, default=0) or 1
            height = content_lines * line_spacing + top_margin + bottom_margin
            # 长文本退回整页排版，由 handright 分页；高度至少能放下第一行
            height = max(min(height, AUTO_PAGE_MAX_HEIGHT), line_height)
        else:
            report_progress("prepare_background", "正在创建背景图", 30)
        background_image_obj = create_notebook_image(
            width,
            height,
            line_spacing,
            top_margin,
            bottom_margin,
            left_margin,
            right_margin,
            font_size,
            isUnderlined,
            transparent=transparent_background,
            # 自动高度正好填满页面，最后一行横线落在 height - bottom_margin 上
            include_last_rule=True,
        )

    template = create_handwriting_template(
        background_image_obj, font, data, transparent_background
    )

    # 创建一个BytesIO对象，用于保存.zip文件的内容
    logger.info(f"data[pdf_save]: {data['pdf_save']}")
    if not data["pdf_save"] == "true":
        report_progress("rendering", "正在生成手写图像", 45)
        # handwrite() 返回惰性 map 对象，只做文本排版（毫秒级），
        # 真正的 CPU 密集渲染在下方 for 循环消费 images 时才触发
        images = handwrite_with_page_breaks(
            text_to_generate, template, seeds=render_seeds
        )
        logger.info("handwrite initial images generated successfully")
        # 创建项目内的临时目录，避免使用系统临时目录
        project_temp_base = "./temp"
        os.makedirs(project_temp_base, exist_ok=True)
        temp_dir = tempfile.mkdtemp(dir=project_temp_base)
        unique_filename = "images_" + str(time.time())
        zip_path = f"./temp/{unique_filename}.zip"
        # 预览模式：检查是否为完整预览模式（本地开发）或单页预览模式（生产环境）
        is_preview = data["preview"] == "true"
        full_preview = data.get("full_preview", "true") if is_preview else None
        if is_preview:
            logger.info(f"Preview mode enabled, full_preview: {full_preview}")

        try:
            preview_images_base64 = []
            try:
                total_images = len(images)
                if total_images <= 0:
                    total_images = 1
            except TypeError:
                total_images = None
            for i, im in enumerate(images):
                if total_images is None:
                    # 兼容 handwrite 返回 map/generator 等无长度可迭代对象
                    dynamic_progress = min(90, 60 + min(i, 30))
                    report_progress("rendering", f"正在处理第 {i + 1} 页", dynamic_progress)
                else:
                    dynamic_progress = min(90, 60 + int((i / total_images) * 25))
                    report_progress("rendering", f"正在处理第 {i + 1}/{total_images} 页", dynamic_progress)
                # 保存每张图像到临时目录
                image_path = os.path.join(temp_dir, f"{i}.png")

                # 使用安全保存函数
                if safe_save_and_close_image(im, image_path):
                    logger.info(f"Image {i} saved successfully")
                else:
                    logger.error(f"Failed to save image {i}")

                del im  # 释放内存

                if is_preview:
                    # 预览模式：读取文件内容到内存
                    with open(image_path, "rb") as f:
                        image_data = f.read()

                    if full_preview == "false":
                        # 单页预览模式（生产环境）：只返回第一张图片，立即返回
                        safe_remove_directory(temp_dir)
                        report_progress("finalizing", "正在返回预览结果", 100)
                        return Response(
                            content=image_data,
                            media_type="image/png",
                        )

                    # 完整预览模式（本地开发）：将图片转换为Base64字符串
                    base64_str = base64.b64encode(image_data).decode('utf-8')
                    preview_images_base64.append(base64_str)

            if is_preview:
                # 完整预览模式：返回包含所有图片Base64字符串的JSON
                # 立即清理整个临时目录
                safe_remove_directory(temp_dir)
                report_progress("finalizing", "正在返回预览结果", 100)

                return JSONResponse(
                    {"status": "success", "images": preview_images_base64}
                )

            if not is_preview:
                report_progress("packaging", "正在打包ZIP文件", 92)
                # 创建ZIP文件
                shutil.make_archive(zip_path[:-4], "zip", temp_dir)

                # 读取ZIP文件到内存，然后立即删除文件
                try:
                    with open(zip_path, "rb") as f:
                        zip_data = f.read()

                    # 立即删除ZIP文件
                    safe_remove_file(zip_path)

                    # 从内存发送文件
                    report_progress("finalizing", "正在返回ZIP结果", 100)
                    response = Response(
                        content=zip_data,
                        media_type="application/zip",
                        headers={
                            "Content-Disposition": "attachment; filename=images.zip"
                        },
                    )
                except Exception as e:
                    logger.error(f"Failed to read ZIP file: {e}")
                    # 降级到直接读文件发送
                    with open(zip_path, "rb") as f:
                        zip_data = f.read()
                    report_progress("finalizing", "正在返回ZIP结果", 100)
                    response = Response(
                        content=zip_data,
                        media_type="application/zip",
                        headers={
                            "Content-Disposition": "attachment; filename=images.zip"
                        },
                    )
            return response
        finally:
            # 使用改进的安全删除函数
            safe_remove_directory(temp_dir)
            # ZIP文件已在上面删除，这里只是保险
    else:
        logger.info("PDF generate")
        # PyMuPDF 只在导出 PDF 这条路径上用到（见文件顶部说明）
        from pdf import generate_pdf

        temp_pdf_file_path = None  # 初始化变量
        report_progress("rendering", "正在生成手写图像", 45)
        # handwrite() 返回惰性 map 对象，CPU 密集渲染在 generate_pdf 内部消费时才触发
        images = handwrite_with_page_breaks(
            text_to_generate, template, seeds=render_seeds
        )
        try:
            report_progress("packaging", "正在导出PDF文件", 92)
            # generate_pdf 会消费惰性 images，渲染在此函数内完成
            temp_pdf_file_path = generate_pdf(images=images)
            with open(temp_pdf_file_path, "rb") as f:
                pdf_data = f.read()
            report_progress("finalizing", "正在返回PDF结果", 100)
            return Response(
                content=pdf_data,
                media_type="application/pdf",
                headers={"Content-Disposition": "attachment; filename=images.pdf"},
            )
        finally:
            # 清理生成的临时 PDF 文件
            if temp_pdf_file_path is not None and os.path.exists(temp_pdf_file_path):
                safe_remove_file(temp_pdf_file_path)
        # 2.9.2026 之前这里忘记删除temp_pdf_file_path, 根据记载是两年前就存在的问题，不知道最近为什么频繁出现
        #     if temp_pdf_file_path is not None:  # 检查变量是否已赋值
        #         for _ in range(5):  # 尝试5次
        #             try:
        #                 os.remove(temp_pdf_file_path)  # 尝试删除文件
        #                 break  # 如果成功删除，跳出循环
        #             except Exception as e:  # 捕获并处理删除文件时可能出现的异常
        #                 logger.error(f"Failed to remove temporary PDF file: {e}")
        #                 time.sleep(1)
        # unique_filename = "images_" + str(time.time()) + ".zip"

        # # 如果用户选择了保存为PDF，将所有图片合并为一个PDF文件
        # pdf_bytes = handwrite(text_to_generate, template, export_pdf=True, file_path=unique_filename)
        # logger.info("pdf generated successfully")
        # # 返回PDF文件
        # # mysql_operation(pdf_io)
        # return send_file(
        #     pdf_bytes,
        #     # attachment_filename="images.pdf",
        #     download_name="images.pdf",
        #     mimetype="application/pdf",
        #     as_attachment=True,
        # )


def _extract_error_message(response_body: bytes) -> Optional[str]:
    """从业务错误响应体里取出可以直接展示给用户的 message。

    generate_handwriting_impl 的业务错误都是 JSONResponse，形状为
    {"status": "error", "message": "..."}（少数几处用 "error"）。解析不出来就返回
    None，由调用方兜底，避免因为一个坏响应体把任务状态写成空错误。
    """
    if not response_body:
        return None
    try:
        payload = json.loads(response_body)
    except ValueError:
        return None
    if isinstance(payload, dict):
        for key in ("message", "error", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
    return None


async def run_generation_task(task_id, base_url, payload):
    set_generation_task(
        task_id,
        status="processing",
        stage="started",
        message="任务已开始",
        progress=1,
    )
    await push_task_status_update(task_id)
    try:
        def progress_notify(**kwargs):
            set_generation_task(task_id, **kwargs)
            asyncio.create_task(push_task_status_update(task_id))

        async with _generation_semaphore:
            # 拿到信号量后，将阶段更新为"正在执行" 由于这里是协程，所以并不会占据很多资源 4.17.2026
            set_generation_task(task_id, stage="executing", message="正在生成中")
            await push_task_status_update(task_id)

            response = await generate_handwriting_impl(
                base_url=base_url,
                progress_hook=progress_notify,
                **payload,
            )
        response_body = response.body if response.body is not None else b""
        response_headers = {}
        if "content-disposition" in response.headers:
            response_headers["Content-Disposition"] = response.headers[
                "content-disposition"
            ]
        # generate_handwriting_impl 的业务错误（缺背景图 400、CPU 过高 429、非法
        # 图片 400…）是 JSONResponse，不是抛异常，所以这里必须自己看状态码。以前
        # 一律写成 completed，前端把它当成功、再去拉 result 只拿到笼统失败，看不到
        # 「缺少背景图」这类真实原因。结果接口本来就有 failed 分支，标成 failed
        # 就能让前端走已有的失败提示，直接把 message 显示出来。
        if response.status_code >= 400:
            set_generation_task(
                task_id,
                status="failed",
                error_message=_extract_error_message(response_body)
                or f"任务处理失败（HTTP {response.status_code}）",
                stage="failed",
                message="任务处理失败",
                response_status_code=response.status_code,
                response_content_type=response.headers.get("content-type")
                or response.media_type
                or "application/octet-stream",
                response_headers=response_headers,
            )
            await push_task_status_update(task_id)
            return

        set_generation_task(
            task_id,
            status="completed",
            response_status_code=response.status_code,
            response_content_type=response.headers.get("content-type")
            or response.media_type
            or "application/octet-stream",
            response_headers=response_headers,
            response_body=response_body,
            stage="completed",
            message="任务处理完成",
            progress=100,
        )
        await push_task_status_update(task_id)
    except Exception as e:
        logger.exception("Generation task failed, task_id=%s", task_id)
        set_generation_task(
            task_id,
            status="failed",
            error_message=str(e),
            stage="failed",
            message="任务处理失败",
        )
        await push_task_status_update(task_id)


@app.post("/api/generate_handwriting")
@limiter.limit("200 per 5 minute")
@handle_exceptions  # 错误捕获的装饰器7.15
async def generate_handwriting(
    request: Request,
    background_tasks: BackgroundTasks,
    params: GenerateHandwritingParams = Depends(form_dependency_from_model(GenerateHandwritingParams)),
    background_image: Union[UploadFile, str] = File(None),
    font_file: Union[UploadFile, str] = File(None),
):
    cleanup_expired_generation_tasks()

    # ── 并发上限检查 ────────────────────────────────────────────────────
    MAX_ACTIVE_TASKS = 8  # pending + processing 总数上限，根据服务器配置调整
    # 队列满时给用户的建议等待时间（秒），固定值比瞎算可靠
    ESTIMATED_WAIT_SECONDS = 60

    active_count = get_generation_active_task_count()
    if active_count >= MAX_ACTIVE_TASKS:
        return JSONResponse(
            {
                "status": "queue_full",
                "message": "当前服务器队列已满，请稍后再试",
                "active_task_count": active_count,
                "max_active_tasks": MAX_ACTIVE_TASKS,
                "estimated_wait_seconds": ESTIMATED_WAIT_SECONDS,
            },
            status_code=503,
        )
    # ────────────────────────────────────────────────────────────────────

    background_image_bytes = None
    # 注意：starlette.datastructures.UploadFile 可能是 fastapi.UploadFile 的运行时类型
    # 用 hasattr 兼容两者：检查是否有 read 方法（UploadFile 特征）
    if hasattr(background_image, "read") and hasattr(background_image, "filename"):
        background_image_bytes = await background_image.read()

    font_file_bytes = None
    # 同样用 hasattr 兼容 starlette 和 fastapi 的 UploadFile
    if hasattr(font_file, "read") and hasattr(font_file, "filename"):
        font_file_bytes = await font_file.read()

    payload = {
        "params": params,
        "background_image": background_image_bytes,
        "font_file": font_file_bytes,
    }

    task_id = uuid4().hex
    now = time.time()
    set_generation_task(
        task_id,
        status="pending",
        stage="queued",
        message="任务排队中",
        progress=0,
        created_at=now,
        updated_at=now,
        response_status_code=None,
        response_content_type=None,
        response_headers={},
        error_message=None,
    )
    background_tasks.add_task(run_generation_task, task_id, str(request.base_url), payload)

    return JSONResponse({"status": "accepted", "task_id": task_id})


@app.websocket("/api/generate_handwriting/ws/{task_id}")
async def generate_handwriting_task_websocket(websocket: WebSocket, task_id: str):
    # WebSocket 不走 HTTP 中间件，也不受 CORS 约束，必须自己校验来源
    if foreign_origin(
        websocket.headers.get("origin"),
        websocket.headers.get("referer"),
        websocket.headers.get("sec-fetch-site"),
    ):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    await register_task_websocket(task_id, websocket)
    try:
        task = get_generation_task(task_id)
        if task is None:
            await websocket.send_json(
                {"status": "error", "message": "Task not found", "task_id": task_id}
            )
            return
        await websocket.send_json(build_task_status_payload(task_id, task=task))

        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await unregister_task_websocket(task_id, websocket)


@app.get("/api/generate_handwriting/task/{task_id}")
@limiter.limit("600 per 5 minute")
@handle_exceptions
async def get_generate_handwriting_task_status(request: Request, task_id: str):
    cleanup_expired_generation_tasks()
    task = get_generation_task(task_id)
    if task is None:
        return JSONResponse(
            {"status": "error", "message": "Task not found"},
            status_code=404,
        )
    return JSONResponse(build_task_status_payload(task_id, task=task))


@app.get("/api/generate_handwriting/task/{task_id}/result")
@limiter.limit("600 per 5 minute")
@handle_exceptions
async def get_generate_handwriting_task_result(request: Request, task_id: str):
    cleanup_expired_generation_tasks()
    task = get_generation_task(task_id)
    if task is None:
        return JSONResponse(
            {"status": "error", "message": "Task not found"},
            status_code=404,
        )

    task_status = task.get("status")
    if task_status in ("pending", "processing"):
        return JSONResponse(
            {"status": "processing", "message": "Task is still running"},
            status_code=409,
        )
    if task_status == "failed":
        pop_generation_task(task_id)
        return JSONResponse(
            {"status": "error", "message": task.get("error_message", "Task failed")},
            status_code=500,
        )

    # 从磁盘文件读取响应体
    result_file_path = task.get("result_file_path")
    response_body = read_result_file(result_file_path) if result_file_path else b""
    if response_body is None:
        response_body = b""

    # 这里**不能** pop 掉任务：GET 带销毁副作用的话，一个跨站的 <img>/<script>
    # 只要 URL 里带对 task_id 就能把用户的结果吃掉（来源头齐全时会被 foreign_origin
    # 挡掉，但老浏览器/WebView 可能三个头都不发）。读取保持幂等，回收交给 TTL ——
    # 「取过但没删」和「压根没取过」走的是同一条 cleanup_expired 路径，磁盘不会多占用。
    # 顺带也修了重试丢结果的问题：下载中途断线时 axios-retry 会重取，以前第二次必 404。
    response = Response(
        content=response_body,
        media_type=task.get("response_content_type") or "application/octet-stream",
        status_code=task.get("response_status_code") or 200,
        headers=task.get("response_headers") or {},
    )
    return response


# @app.after_request
# def cleanup(response):
#     # 从请求上下文中获取文件路径
#     temp_file_path = getattr(request, 'temp_file_path', None)
#     if temp_file_path is not None:
#         # 尝试删除文件
#         try:
#             os.remove(temp_file_path)
#         except Exception as e:
#             app.logger.error(f"Failed to remove temporary PDF file: {e}")
#     # 返回原始响应
#     return response


@app.post("/api/textfileprocess")
@limiter.limit("200 per 5 minute")
async def textfileprocess(request: Request, file: UploadFile = File(...)):
    if file is None or file.filename == "":
        return JSONResponse({"error": "No file part in the request"}, status_code=400)

    if file and (
        file.filename.endswith(".docx")
        or file.filename.endswith(".pdf")
        or file.filename.endswith(".doc")
        or file.filename.endswith(".txt")
        or file.filename.endswith(".rtf")
    ):
        filename = secure_filename(file.filename)
        filepath = os.path.join(".", "textfileprocess", filename)  # 临时目录
        content = await file.read()
        with open(filepath, "wb") as f:
            f.write(content)
        text = "读取失败"  # Default value for text
        try:
            if file.filename.endswith(".docx"):
                text = convert_docx_to_text(filepath)
            elif file.filename.endswith(".pdf"):
                text = read_pdf(filepath)
            elif file.filename.endswith(".txt") or file.filename.endswith(".rtf"):
                with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            elif file.filename.endswith(".doc"):
                text = "doc文件暂不支持"
        except Exception as e:
            return JSONResponse(
                {"error": f"Error reading file: {str(e)}"}, status_code=500
            )

        # 删除临时文件
        safe_remove_file(filepath)

        return JSONResponse({"text": text})

    return JSONResponse({"error": "Invalid file type"}, status_code=400)


@app.post("/api/imagefileprocess")
@limiter.limit("200 per 5 minute")
async def imagefileprocess(request: Request, file: UploadFile = File(...)):
    if file is None or file.filename == "":
        return JSONResponse({"error": "No file part in the request"}, status_code=400)

    if file and (
        file.filename.endswith(".jpf")
        or file.filename.endswith(".png")
        or file.filename.endswith(".jpg")
        or file.filename.endswith(".jpeg")
    ):
        filename = secure_filename(file.filename)
        filepath = os.path.join("./imagefileprocess", filename)
        content = await file.read()
        with open(filepath, "wb") as f:
            f.write(content)
        # opencv + sklearn 只在图片边距检测这条路径上用到（见文件顶部说明）
        from identify import ImageIdentificationError, identify_distance

        try:
            (
                avg_l_whitespace,
                avg_r_whitespace,
                avg_t_whitespace,
                avg_b_whitespace,
                avg_distance,
            ) = identify_distance(filepath)
        except ImageIdentificationError as exc:
            # 识别不出来是正常结果，不是服务端故障：回 422 让前端把原因告诉用户，
            # 且不要返回任何占位边距，免得覆盖用户已经填好的参数
            safe_remove_file(filepath)
            return JSONResponse({"error": str(exc)}, status_code=422)

        safe_remove_file(filepath)
        return JSONResponse(
            {
                "marginLeft": avg_l_whitespace,
                "marginRight": avg_r_whitespace,
                "marginTop": avg_t_whitespace,
                "marginBottom": avg_b_whitespace,
                "lineSpacing": avg_distance,
            }
        )
    else:
        return JSONResponse({"error": "Invalid file type"}, status_code=400)


def get_filenames_in_dir(directory):
    return [
        f
        for f in os.listdir(directory)
        if os.path.isfile(os.path.join(directory, f)) and f.endswith(".ttf")
    ]


@app.get("/api/fonts_info")
def get_fonts_info():
    filenames = get_filenames_in_dir(font_assets_dir)
    logger.info(f"filenames: {filenames}")
    if filenames == []:
        return JSONResponse({"error": "fontfile not found"}, status_code=400)
    return JSONResponse(filenames)


@app.get("/api/version")
def get_version():
    """给前端页面展示的版本号。"""
    return JSONResponse({"version": app_version})


def mysql_operation(image_data):
    # cursor = current_app.cnx.cursor()
    # username = session["username"]
    username = None  # session 已移除
    # 先检查用户是否已存在
    # cursor.execute("SELECT * FROM user_images WHERE username=%s", (username,))
    # result = cursor.fetchone()

    # 根据查询结果来判断应该插入新纪录还是更新旧纪录
    # if result is None:
    #     # 如果用户不存在，插入新纪录
    #     sql = "INSERT INTO user_images (username, image) VALUES (%s, %s)"
    #     params = (username, image_data)
    # else:
    #     # 如果用户已存在，更新旧纪录
    #     sql = "UPDATE user_images SET image=%s WHERE username=%s"
    #     params = (image_data, username)
    try:
        pass
        # 执行 SQL 语句
        # 提交到数据库执行
        # cursor.execute(sql, params)
        # current_app.cnx.commit()
    except Exception as e:
        # 发生错误时回滚
        # current_app.cnx.rollback()
        logger.info(f"An error occurred: {e}")


# @app.route("/api/login", methods=["POST"])
# def login():
#     data = request.get_json()
#     username = data.get("username")
#     password = data.get("password")
#     logger.info(f"Received username: {username}")  # 打印接收到的用户名
#     logger.info(f"Received password: {password}")  # 打印接收到的密码
#     try:
#         cursor = current_app.cnx.cursor()
#         cursor.execute(
#             f"SELECT password FROM user_images WHERE username=%s", (username,)
#         )
#         result = cursor.fetchone()
#     except Exception as e:
#         logger.error(f"An error occurred: {e}")
#         return jsonify({"error": "An error occurred"}), 500

#     if result and result[0] == password:
#         session["username"] = username
#         session.permanent = True
#         logger.info(f"Login success for user: {username}")
#         return {"status": "success"}, 200
#     else:
#         logger.error(f"Login failed for user: {username}")
#         return {
#             "status": "failed",
#             "error": "Login failed. Check your username and password.",
#         }, 401


# @app.route("/api/register", methods=["POST"])
# def register():
#     data = request.get_json()
#     username = data.get("username")
#     password = data.get("password")
#     try:
#         cursor = current_app.cnx.cursor()
#         cursor.execute(f"SELECT * FROM user_images WHERE username=%s", (username,))
#         result = cursor.fetchone()
#     except Exception as e:
#         logger.error(f"An error occurred: {e}")
#         return jsonify({"error": "An error occurred"}), 500

#     if not result:
#         try:
#             cursor.execute(
#                 f"INSERT INTO user_images (username, password) VALUES (%s, %s)",
#                 (username, password),
#             )
#             current_app.cnx.commit()
#             session["username"] = username
#             logger.info(f"User: {username} registered successfully.")
#             return jsonify(
#                 {
#                     "status": "success",
#                     "message": "Account created successfully. You can now log in.",
#                 }
#             )
#         except mysql.connector.Error as err:
#             logger.error(f"Failed to insert user: {username} into DB. Error: {err}")
#             return (
#                 jsonify(
#                     {
#                         "status": "fail",
#                         "message": "Error occurred during registration.",
#                     }
#                 ),
#                 500,
#             )
#     else:
#         logger.error(f"Username: {username} already exists.")
#         return (
#             jsonify(
#                 {
#                     "status": "fail",
#                     "message": "Username already exists. Choose a different one.",
#                 }
#             ),
#             400,
#         )


# 捕获所有未捕获的异常，返回给前端，只能用于生产环境7.12
# @app.errorhandler(Exception)
# def handle_exception(e):
#     # Pass the error to Flask's default error handling.
#       tb = traceback.format_exception(etype=type(e), value=e, tb=e.__traceback__)
#     response = {
#
#             "type": type(e).__name__,  # The type of the exception
#             "message": str(e),  # The message of the exception
#
#     }
#     return jsonify(response), 500


# @app.before_request
# def before_request():
#     if enable_user_auth.lower() == "true":
#         current_app.cnx = mysql.connector.connect(
#             host=mysql_host, user="myuser", password="mypassword", database="mydatabase"
#         )
#     else:
#         pass


@app.middleware("http")
async def after_request(request: Request, call_next):
    response = await call_next(request)
    if enable_user_auth.lower() == "true":
        # if hasattr(current_app, "cnx"):
        #     current_app.cnx.close()
        # 仅用于调试 7.13
        # session.clear()
        return response
    # 桌面版没有控制台，跳过逐请求打印
    if not DESKTOP_MODE:
        print(response)
    return response


# ── 桌面版：托管打包进 exe 的前端构建产物 ────────────────────────────
# 由 desktop_main.py 指向随包分发的 frontend/dist；仓库内运行时不设该变量，
# 路由行为与改动前完全一致（仍是纯 API 服务，静态资源交给 nginx）。
DIST_DIR = os.getenv("HANDWRITING_DIST_DIR", "")


def _resolve_dist_file(rel_path):
    """在 DIST_DIR 内解析相对路径并阻止路径穿越，非文件返回 None。"""
    if not DIST_DIR:
        return None
    root = os.path.realpath(DIST_DIR)
    target = os.path.realpath(os.path.join(root, rel_path))
    if target != root and not target.startswith(root + os.sep):
        return None
    return target if os.path.isfile(target) else None


if DIST_DIR and os.path.isdir(DIST_DIR):
    _NO_STORE = {"Cache-Control": "no-store"}

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        # 未匹配的 /api 路径应返回 404，而不是回落到 index.html
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")

        file_path = _resolve_dist_file(full_path)
        if file_path is None:
            # history 模式路由（/About、/Introduce 等）回落到 index.html
            index_path = os.path.join(DIST_DIR, "index.html")
            if not os.path.isfile(index_path):
                raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(index_path, media_type="text/html", headers=_NO_STORE)

        media_type = mimetypes.guess_type(file_path)[0]
        # index.html 不缓存，与 nginx.conf 的 no-store 保持一致
        headers = _NO_STORE if os.path.basename(file_path) == "index.html" else None
        return FileResponse(file_path, media_type=media_type, headers=headers)


if __name__ == "__main__":
    import uvicorn

    # 启动时清理之前标记的目录
    cleanup_marked_directories()
    uvicorn.run(app, host="0.0.0.0", port=5005)


# poetry
def main():
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=5005)

    # good luck 6/16/2023
    # thank you 2/14/2025


"""    
数据库初始化操作

CREATE TABLE user_images (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(255) UNIQUE, 
    password VARCHAR(255), 
    image BLOB,
    upload_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);


数据库结构
mysql -u root -p进入数据库
USE your_database;数据库中的一个库
describe user_images;表：
"""
