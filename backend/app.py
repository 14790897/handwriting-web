import asyncio
import base64
import itertools
import json
import math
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


def remove_upload_temp_file(file_path):
    """2026-12-18：删除上传临时文件；失败时标记为延迟清理，避免定时清理误删进行中的上传。"""
    if safe_remove_file(file_path):
        return True
    try:
        # 2026-12-18：请求已完成但文件暂时删不掉时先清空内容，避免延迟删除积压占用磁盘
        if os.path.isfile(file_path):
            with open(file_path, "wb"):
                pass
    except OSError as exc:
        logger.warning(f"清空延迟清理的上传临时文件失败: {file_path}: {exc}")
    try:
        schedule_clean.defer_upload_cleanup(file_path)
    except OSError as exc:
        logger.warning(f"标记上传临时文件延迟清理失败: {file_path}: {exc}")
    logger.warning(f"上传临时文件暂未删除，将由定时清理处理: {file_path}")
    return False


def extract_uploaded_text(file_path, original_filename):
    """2026-12-18：从上传临时文件提取正文；由接口放到工作者线程执行避免阻塞事件循环。"""
    if original_filename.endswith(".docx"):
        return convert_docx_to_text(file_path)
    if original_filename.endswith(".pdf"):
        return read_pdf(file_path)
    if original_filename.endswith(".txt") or original_filename.endswith(".rtf"):
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    if original_filename.endswith(".doc"):
        return "doc文件暂不支持"
    return "读取失败"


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


def _docx_emit_cell_items(items, cell_lines_list, resolve_chunk, refs):
    """2026-12-18：渲染一行里的单元格；AlternateContent 按渲染结果选分支并复用输出。"""
    from docx.oxml.ns import qn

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


def _docx_parse_xml(data):
    """2026-12-18：解析用户上传 docx 内的 XML，关闭实体解析与外部 DTD，防 XXE。"""
    from lxml import etree

    return etree.fromstring(
        data,
        etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True),
    )


def _normalize_docx_root(root):
    """2026-12-18：把 Strict OOXML 的 w / r / m 命名空间映射回 transitional。"""
    strict_w = "{%s}" % _STRICT_W_NS
    if not root.tag.startswith(strict_w):
        return False
    for prefix, target in (
        (strict_w, "{%s}" % _W_NS),
        ("{%s}" % _STRICT_R_NS, "{%s}" % _R_NS),
        ("{%s}" % _STRICT_M_NS, "{%s}" % _M_NS),
    ):
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            if element.tag.startswith(prefix):
                element.tag = target + element.tag[len(prefix):]
            for name in list(element.attrib):
                if name.startswith(prefix):
                    element.attrib[target + name[len(prefix):]] = element.attrib.pop(name)
    return True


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


class _DocxLimitError(ValueError):
    """2026-12-18：docx 展开体积或嵌套深度超限（接口层转成受控 4xx）。"""

    def __init__(self, message, status_code=413):
        super().__init__(message)
        self.status_code = status_code


class _DocxReadBudget:
    """2026-12-18：主文档与内嵌 docx 分片共享的解压读取与 HTML 渲染预算。"""

    def __init__(self):
        self.max_part_bytes = _DOCX_MAX_PART_BYTES
        self.max_total_bytes = _DOCX_MAX_TOTAL_BYTES
        self.used = 0
        self.max_html_depth = _DOCX_MAX_HTML_DEPTH
        self.max_html_nodes = _DOCX_MAX_HTML_NODES
        self.max_html_work = _DOCX_MAX_HTML_WORK
        self.html_nodes = 0
        self.html_work = 0

    def charge_html_node(self):
        self.html_nodes += 1
        if self.html_nodes > self.max_html_nodes:
            raise _DocxLimitError("DOCX HTML content is too complex to process")

    def charge_html_work(self, amount):
        self.html_work += amount
        if self.html_work > self.max_html_work:
            raise _DocxLimitError("DOCX HTML content is too complex to process")

    def check_html_depth(self, depth):
        if depth > self.max_html_depth:
            raise _DocxLimitError(
                "DOCX HTML nesting is too deep to process", status_code=400
            )


class _DocxChunkResolver:
    """2026-12-18：绑定所属包、部件、读取预算与嵌套深度的 altChunk 解析器。"""

    def __init__(self, package, source_part):
        self.package = package
        self.source_part = source_part
        self.budget = package.budget
        self.depth = package.depth

    def __call__(self, rid):
        return self.package._resolve_chunk(self.source_part, rid)


class _DocxPackage:
    """2026-12-18：直接按 ZIP 与 OPC 关系文件读取 docx 包。

    python-docx 0.8.11 会把某些内嵌 altChunk（如 content type 为
    wordprocessingml.document.main+xml 的完整 docx）当主文档解析而直接打不开宿主，
    这里只按关系文件找主文档、脚注/尾注和 altChunk，分片始终保持为不透明字节。
    """

    def __init__(self, source, budget=None, depth=0):
        import zipfile

        self.budget = budget if budget is not None else _DocxReadBudget()
        self.depth = depth
        self._zip = zipfile.ZipFile(source)
        self._names = set(self._zip.namelist())
        # 2026-12-18：OPC 部件名大小写不敏感，按小写建索引再解析成包内实际名称
        self._lower_names = {name.lower(): name for name in self._names}
        self._rels_cache = {}
        try:
            self._content_types = self._read_content_types()
            self.main_part = self._find_main_part()
            root = _docx_parse_xml(self.read_part(self.main_part))
            _normalize_docx_root(root)
            self.body = root.find("{%s}body" % _W_NS)
            if self.body is None:
                raise ValueError("docx 主文档缺少 w:body")
        except Exception:
            self._zip.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._zip.close()

    def actual_part_name(self, part_name):
        if part_name in self._names:
            return part_name
        return self._lower_names.get(part_name.lower())

    def read_part(self, part_path):
        info = self._zip.getinfo(part_path)
        remaining = self.budget.max_total_bytes - self.budget.used
        if info.file_size > self.budget.max_part_bytes:
            raise _DocxLimitError("DOCX content is too large to process")
        if info.file_size > remaining:
            raise _DocxLimitError("DOCX expanded content is too large to process")
        limit = min(self.budget.max_part_bytes, remaining)
        chunks = []
        size = 0
        try:
            with self._zip.open(info) as stream:
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise _DocxLimitError("DOCX content is too large to process")
                    chunks.append(chunk)
        finally:
            # 2026-12-18：即使流在 CRC 校验等处抛错，也按准入 / 已产出字节扣减共享预算
            self.budget.used += min(limit, max(info.file_size, size))
        return b"".join(chunks)

    def _read_content_types(self):
        defaults = {}
        overrides = {}
        content_types_part = self.actual_part_name("[Content_Types].xml")
        if content_types_part is None:
            return defaults, overrides
        try:
            root = _docx_parse_xml(self.read_part(content_types_part))
        except _DocxLimitError:
            raise
        except Exception:
            return defaults, overrides
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            local = element.tag.rsplit("}", 1)[-1]
            if local == "Default":
                extension = (element.get("Extension") or "").lstrip(".").lower()
                content_type = element.get("ContentType")
                if extension and content_type:
                    defaults[extension] = content_type
            elif local == "Override":
                part_name = element.get("PartName") or ""
                content_type = element.get("ContentType")
                if part_name and content_type:
                    overrides[part_name.lstrip("/").lower()] = content_type
        return defaults, overrides

    def content_type_for(self, part_path):
        normalized = part_path.lstrip("/")
        declared = self._content_types[1].get(normalized.lower())
        if declared:
            return declared
        extension = normalized.rsplit(".", 1)[-1].lower() if "." in normalized else ""
        declared = self._content_types[0].get(extension)
        if declared:
            return declared
        return _DOCX_CHUNK_TYPE_BY_EXT.get(extension, "application/octet-stream")

    def _read_rels(self, part_path):
        import posixpath

        if part_path in self._rels_cache:
            return self._rels_cache[part_path]
        directory = posixpath.dirname(part_path)
        basename = posixpath.basename(part_path)
        if directory:
            rels_path = posixpath.join(directory, "_rels", basename + ".rels")
        else:
            rels_path = posixpath.join("_rels", basename + ".rels")
        rels = {}
        actual_rels = self.actual_part_name(rels_path)
        if actual_rels is not None:
            try:
                root = _docx_parse_xml(self.read_part(actual_rels))
                for element in root.iter():
                    if not isinstance(element.tag, str):
                        continue
                    if element.tag.rsplit("}", 1)[-1] != "Relationship":
                        continue
                    rid = element.get("Id")
                    target = element.get("Target")
                    if not rid or not target:
                        continue
                    if (element.get("TargetMode") or "").lower() == "external":
                        continue
                    if target.startswith("/"):
                        resolved = posixpath.normpath(target.lstrip("/"))
                    else:
                        resolved = posixpath.normpath(posixpath.join(directory, target))
                    rels[rid] = (element.get("Type") or "", resolved)
            except _DocxLimitError:
                raise
            except Exception:
                rels = {}
        self._rels_cache[part_path] = rels
        return rels

    def _find_main_part(self):
        import posixpath

        for rel_type, target in self._read_rels("").values():
            if rel_type.rsplit("/", 1)[-1] == "officeDocument":
                actual = self.actual_part_name(target)
                if actual is not None:
                    return actual
        fallback = posixpath.join("word", "document.xml")
        actual = self.actual_part_name(fallback)
        if actual is not None:
            return actual
        raise ValueError("docx 找不到主文档部件")

    def _resolve_chunk(self, source_part, rid):
        import zipfile
        import zlib

        rel = self._read_rels(source_part).get(rid)
        if rel is None:
            return None
        _, target = rel
        actual = self.actual_part_name(target)
        if actual is None:
            return None
        try:
            data = self.read_part(actual)
        except (zipfile.BadZipFile, zlib.error, OSError) as exc:
            # 2026-12-18：可选分片 ZIP 完整性损坏（含 BZIP2 抛出 OSError）按空分片处理，
            # 让渲染器继续尝试 Fallback；read_part 的 finally 已经扣过预算，超限错误不在此捕获
            logger.warning("docx 可选分片损坏，已按空内容处理: %s (%s)", actual, exc)
            return None
        return self.content_type_for(actual), data

    def resolver_for(self, source_part):
        return _DocxChunkResolver(self, source_part)

    def load_notes(self, kinds=None):
        """2026-12-18：读取脚注 / 尾注部件，返回 {kind: {id: (元素, 所属部件路径)}}。

        kinds 为 None 时读取两类；传入集合时只读被引用的注文部件，避免未引用的大部件触发限制或额外 IO。
        """
        import posixpath

        if kinds is None:
            wanted = {"footnote", "endnote"}
        elif isinstance(kinds, str):
            wanted = {kinds}
        else:
            wanted = set(kinds)
        notes = {"footnote": {}, "endnote": {}}
        main_dir = posixpath.dirname(self.main_part)
        main_rels = self._read_rels(self.main_part)
        for kind, suffix, tag in (
            ("footnote", "footnotes", "footnote"),
            ("endnote", "endnotes", "endnote"),
        ):
            if kind not in wanted:
                continue
            part_path = None
            for rel_type, target in main_rels.values():
                if rel_type.rsplit("/", 1)[-1] == suffix:
                    actual = self.actual_part_name(target)
                    if actual is not None:
                        part_path = actual
                        break
            if part_path is None:
                conventional = posixpath.join(main_dir, suffix + ".xml")
                part_path = self.actual_part_name(conventional)
            if part_path is None:
                continue
            try:
                root = _docx_parse_xml(self.read_part(part_path))
            except _DocxLimitError:
                raise
            except Exception:
                continue
            _normalize_docx_root(root)
            for element in root:
                if not isinstance(element.tag, str):
                    continue
                if element.tag != "{%s}%s" % (_W_NS, tag):
                    continue
                note_type = element.get("{%s}type" % _W_NS)
                if note_type is not None and note_type != "normal":
                    # 2026-12-18：separator / continuationSeparator 等占位注不是正文
                    continue
                note_id = element.get("{%s}id" % _W_NS)
                if note_id is not None:
                    notes[kind][note_id] = (element, part_path)
        return notes


def _decode_docx_chunk_text(data, charset=None):
    """2026-12-18：解码分片文本，优先识别 Unicode BOM，再试声明的 charset 与兼容编码。"""
    candidates = []
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        candidates.append("utf-32")
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")
    elif data.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    if charset:
        candidates.append(charset)
    match = re.search(rb"charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", data[:4096], re.I)
    if match:
        candidates.append(match.group(1).decode("ascii", "ignore"))
    candidates.extend(["utf-8", "gb18030"])
    seen = set()
    for encoding in candidates:
        if not encoding or encoding.lower() in seen:
            continue
        seen.add(encoding.lower())
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="ignore")


def _html_chunk_lines(data, charset=None, budget=None):
    """2026-12-18：把 altChunk 的 HTML 分片转成文本行。

    先建一棵宽松的 DOM（补上省略的 </td> / </tr> / </table>），再遍历输出：
    块级标签断行，表格一行输出一行，单元格里的嵌套表格按多行单元格对齐，不会丢外层文字。
    HTML 标签深度、节点数和累计渲染工作量都受 budget 约束，超限抛 _DocxLimitError。
    """
    from html.parser import HTMLParser

    budget = budget if budget is not None else _DocxReadBudget()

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

    parser = TreeBuilder(budget)
    parser.feed(_decode_docx_chunk_text(data, charset))
    parser.close()

    has_block, has_br = has_block_maps(parser.root)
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
    frames = [new_sequence_frame(parser.root, "blocks", result)]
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


def _docx_altchunk_lines(alt_chunk, lines, resolve_chunk):
    """2026-12-18：读 w:altChunk 引用的分片：HTML / MHT / 内嵌 docx / 纯文本。"""
    import io
    from email import message_from_bytes
    from email.message import Message

    rid = alt_chunk.get("{%s}id" % _R_NS)
    chunk = resolve_chunk(rid) if rid and resolve_chunk else None
    if not chunk:
        return
    content_type, blob = chunk
    budget = getattr(resolve_chunk, "budget", None)
    # 2026-12-18：ContentType 可能带参数（如 charset=utf-16），按 MIME 头解析出媒体类型和字符集
    mime = Message()
    if content_type:
        mime["content-type"] = content_type
        media_type = mime.get_content_type().lower()
        charset = mime.get_content_charset()
    else:
        media_type = ""
        charset = None
    if media_type in ("text/html", "application/xhtml+xml"):
        lines.extend(_html_chunk_lines(blob, charset, budget=budget))
    elif media_type in _DOCX_EMBEDDED_DOCX_TYPES:
        resolver = resolve_chunk
        depth = getattr(resolver, "depth", 0) + 1
        if depth > _DOCX_MAX_NESTING_DEPTH:
            raise _DocxLimitError(
                "DOCX nested content is too deep to process", status_code=400
            )
        try:
            with _DocxPackage(io.BytesIO(blob), budget=budget, depth=depth) as embedded:
                lines.extend(_docx_package_lines(embedded))
        except _DocxLimitError:
            raise
        except Exception as exc:  # noqa: BLE001 单个分片损坏不应让整篇提取失败
            logger.warning("docx 内嵌 altChunk 分片解析失败，已跳过: %s", exc)
    elif media_type in ("message/rfc822", "multipart/related"):
        message = message_from_bytes(blob)
        for part in message.walk():
            if part.get_content_type() != "text/html":
                continue
            payload = part.get_payload(decode=True) or b""
            lines.extend(
                _html_chunk_lines(payload, part.get_content_charset(), budget=budget)
            )
            return
    elif media_type.startswith("text/plain"):
        lines.extend(_decode_docx_chunk_text(blob, charset).splitlines())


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


# pandoc 的 plain writer 读不到（或者会画坏）下面这些结构里的文字，命中就走 read_docx：
#   w:tbl          表格会被画成一行行横线，正好撞上 "---" 分页标记
#   w:txbxContent  文本框（PDF 转 Word 保持版式时表格常整个在这里），pandoc 直接丢
#   w:customXml    customXml 包裹的段落 / 表格 / run，pandoc 直接丢
#   w:fldSimple    简单域的结果文字，pandoc 直接丢
#   w:altChunk     外部分片（HTML / 内嵌 docx）里的正文和表格，pandoc 直接丢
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


def convert_docx_to_text(docx_file_path):
    # 转换文件为纯文本格式，并返回转换后的文本内容
    # 2026-10-21：pandoc 的 plain writer 会把表格画成一行行横线（"  ----------..."），
    # 这些行正好命中分页标记 _PAGE_BREAK_RE（只含 3 个以上横线的行），
    # 于是文档里有几个表格就多出几处分页，单元格之间还夹着大段对齐空格。
    # 带表格的文档改用自己的提取，逐行输出单元格文字。
    # 2026-12-18：文本框、customXml、简单域、altChunk 里的文字 pandoc 也会整块丢掉，
    # 同样改走 read_docx；普通文档仍然用 pandoc（保留列表符号等格式）。
    if _pandoc_available:
        try:
            needs_own_extractor = _docx_needs_own_extractor(docx_file_path)
        except _DocxLimitError:
            raise
        except Exception as exc:  # noqa: BLE001
            # 2026-12-18：结构探测失败（损坏或非标准文档等）交回 pandoc 尝试，别直接 500
            logger.warning("无法解析 %s 的结构，改用 pandoc: %s", docx_file_path, exc)
            needs_own_extractor = False
        if not needs_own_extractor:
            try:
                return pypandoc.convert_file(docx_file_path, 'plain')
            except (OSError, RuntimeError) as exc:
                # 2026-12-18：旧版 pandoc 不支持 Strict OpenXML 等格式时会抛异常，
                # 退回自有提取器保底读出文字（可能损失列表符号等格式）
                logger.warning(
                    "pandoc 转换 %s 失败，改用自有提取器: %s", docx_file_path, exc
                )
                return read_docx(docx_file_path)
    if not _pandoc_available:
        logger.warning(
            "pandoc 不可用，改用自有提取器 %s（保留段落换行与表格文字，列表符号等格式会丢失）",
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
    调用方必须把同一组 seeds 传给正式渲染 —— 排版受随机扰动影响，两次排版用不同
    随机序列时行数可能差一行，最后一行会溢出到下一页。
    依赖 handrightbeta >= 8.7.1：涂改挑“错字”也走 seed 后的 rand，同一 seed
    下两次排版连错字都一致（8.7.0 用的是全局 random，曾需要调用方自行重置）。
    """
    counts = []
    for chunk, seed in zip(chunks, seeds):
        pages = handwrite(
            chunk,
            template,
            seed=seed,
            mapper=lambda renderer, pages: pages,
        )
        counts.append(sum(1 for _ in pages))
    return counts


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
    return itertools.chain.from_iterable(
        handwrite(chunk, template, seed=seed) for chunk, seed in zip(chunks, seeds)
    )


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
        # 2026-12-18：临时路径只保留 UUID 与扩展名，避免长文件名使路径超过文件系统组件上限
        extension = os.path.splitext(file.filename)[1].lower()
        filepath = os.path.join(".", "textfileprocess", f"{uuid4().hex}{extension}")
        content = await file.read()
        with open(filepath, "wb") as f:
            f.write(content)
        try:
            text = await asyncio.to_thread(
                extract_uploaded_text, filepath, file.filename
            )
        except _DocxLimitError as e:
            # 2026-12-18：展开体积或嵌套深度超限属于上传内容问题，返回受控 4xx 而不是 500
            remove_upload_temp_file(filepath)
            return JSONResponse({"error": str(e)}, status_code=e.status_code)
        except Exception as e:
            remove_upload_temp_file(filepath)
            return JSONResponse(
                {"error": f"Error reading file: {str(e)}"}, status_code=500
            )

        # 删除临时文件
        remove_upload_temp_file(filepath)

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
